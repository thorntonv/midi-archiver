from __future__ import annotations

import logging
import os
import queue
import shutil
import subprocess
import threading
from pathlib import Path

from .catalog import Catalog
from .config import AppConfig


LOGGER = logging.getLogger(__name__)


class PreviewRenderer:
    def __init__(self, config: AppConfig):
        self.config = config
        self.catalog_path = config.storage.root / "catalog" / "catalog.sqlite3"
        self.jobs: queue.Queue[str | None] = queue.Queue(maxsize=100)
        self.queued: set[str] = set()
        self.states: dict[str, dict[str, str]] = {}
        self.lock = threading.Lock()
        self.thread = threading.Thread(
            target=self._run, name="preview-renderer", daemon=True
        )
        self.thread.start()

    def request(self, session_id: str) -> dict[str, str]:
        with self.lock:
            state = self.states.get(session_id)
            if state and state["state"] in ("queued", "rendering"):
                return state
            self.states[session_id] = {"state": "queued"}
            self.queued.add(session_id)
        try:
            self.jobs.put_nowait(session_id)
        except queue.Full:
            with self.lock:
                self.queued.discard(session_id)
                self.states[session_id] = {
                    "state": "failed",
                    "error": "preview queue is full",
                }
        return self.status(session_id)

    def status(self, session_id: str) -> dict[str, str]:
        with self.lock:
            return dict(self.states.get(session_id, {"state": "not_requested"}))

    def _set(self, session_id: str, state: str, error: str = "") -> None:
        with self.lock:
            value = {"state": state}
            if error:
                value["error"] = error
            self.states[session_id] = value
            if state not in ("queued", "rendering"):
                self.queued.discard(session_id)

    def _run(self) -> None:
        while True:
            session_id = self.jobs.get()
            if session_id is None:
                return
            self._set(session_id, "rendering")
            try:
                self._render(session_id)
            except Exception as error:
                LOGGER.exception("Unable to render preview for %s", session_id)
                self._set(session_id, "failed", str(error))
            else:
                self._set(session_id, "ready")
            finally:
                self.jobs.task_done()

    def _render(self, session_id: str) -> None:
        with Catalog(self.catalog_path) as catalog:
            session = catalog.get_session(session_id)
            if session is None:
                raise RuntimeError("session no longer exists")
            existing = session.get("audio_path")
            if existing and Path(existing).is_file():
                return
            midi_path = Path(session["midi_path"])
            duration_seconds = max(
                0.0,
                (session["end_wall_time_ns"] - session["start_wall_time_ns"])
                / 1_000_000_000,
            )
            if duration_seconds > self.config.preview.maximum_session_seconds:
                raise RuntimeError("session is too long for an audio preview")
            destination_root = self.config.storage.root / "exports" / "audio"
            destination_root.mkdir(parents=True, exist_ok=True)
            # Stereo PCM is normally four bytes/frame. Use eight plus a tail as
            # a conservative bound, then preserve the recorder's free-space floor.
            expected_bytes = int(
                (duration_seconds + 10) * self.config.preview.sample_rate * 8
            )
            self._make_room(destination_root, expected_bytes)
            destination = destination_root / f"{session_id}.wav"
            temporary = destination.with_name(f".{session_id}.tmp.wav")
            temporary.unlink(missing_ok=True)
            command = [
                self.config.preview.fluidsynth,
                "-ni",
                "-F",
                str(temporary),
                "-r",
                str(self.config.preview.sample_rate),
                str(self.config.preview.soundfont),
                str(midi_path),
            ]
            if os.name != "nt":
                prlimit = shutil.which("prlimit")
                nice = shutil.which("nice")
                if not prlimit or not nice:
                    raise RuntimeError("prlimit and nice are required for safe previews")
                command = [
                    prlimit,
                    f"--fsize={expected_bytes}:{expected_bytes}",
                    "--",
                    nice,
                    "-n",
                    "10",
                    *command,
                ]
            try:
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=600,
                    check=False,
                )
                if completed.returncode != 0 or not temporary.is_file():
                    detail = completed.stderr.strip() or completed.stdout.strip()
                    raise RuntimeError(
                        f"FluidSynth exited with {completed.returncode}: {detail[-500:]}"
                    )
                if temporary.stat().st_size > expected_bytes:
                    raise RuntimeError("audio preview exceeded its safe size limit")
                with temporary.open("rb") as output:
                    os.fsync(output.fileno())
                os.replace(temporary, destination)
                catalog.set_audio_path(session_id, destination)
            finally:
                temporary.unlink(missing_ok=True)

    def _make_room(self, root: Path, required_bytes: int) -> None:
        previews = sorted(
            (path for path in root.glob("*.wav") if path.is_file()),
            key=lambda path: path.stat().st_mtime_ns,
        )
        used = sum(path.stat().st_size for path in previews)
        while previews and (
            used + required_bytes > self.config.preview.maximum_cache_bytes
            or shutil.disk_usage(self.config.storage.root).free - required_bytes
            < self.config.storage.minimum_free_bytes
        ):
            oldest = previews.pop(0)
            size = oldest.stat().st_size
            oldest.unlink()
            used -= size
        if used + required_bytes > self.config.preview.maximum_cache_bytes:
            raise RuntimeError("audio preview cache limit reached")
        if (
            shutil.disk_usage(self.config.storage.root).free - required_bytes
            < self.config.storage.minimum_free_bytes
        ):
            raise RuntimeError("not enough free space for an audio preview")
