from __future__ import annotations

import argparse
import itertools
import logging
import os
import queue
import shutil
import signal
import threading
import time
import uuid
from pathlib import Path

from .config import AppConfig, load_config
from .devices import DeviceSupervisor, MidiBackend, RtMidiBackend
from .atomic import fsync_directory
from .journal import SegmentWriter, recover_open_segments, repair_missing_checksums
from .model import MidiEvent
from .status import StatusFile
from .systemd import ready, stopping, watchdog


LOGGER = logging.getLogger(__name__)


class JournalPump:
    def __init__(self, config: AppConfig, instance_id: str):
        self.config = config
        self.instance_id = instance_id
        self.events: queue.Queue[MidiEvent] = queue.Queue(maxsize=65_536)
        self.stop_requested = threading.Event()
        self.failure: BaseException | None = None
        self.thread = threading.Thread(target=self._run, name="journal-writer")
        self.ready_event = threading.Event()
        self.segment: SegmentWriter | None = None
        self.last_sync_monotonic_ns = 0
        self.total_events = 0

    def start(self) -> None:
        self.thread.start()
        if not self.ready_event.wait(timeout=10):
            raise RuntimeError("journal writer did not become ready within 10 seconds")
        if self.failure is not None:
            raise RuntimeError("journal writer failed during startup") from self.failure

    def append(self, event: MidiEvent) -> None:
        if self.failure is not None:
            raise RuntimeError("journal writer failed") from self.failure
        try:
            self.events.put_nowait(event)
        except queue.Full as error:
            raise RuntimeError("journal queue exhausted; refusing silent data loss") from error

    def _new_segment(self) -> SegmentWriter:
        return SegmentWriter(
            self.config.storage.root / "journal", instance_id=self.instance_id
        )

    def _run(self) -> None:
        sync_ns = self.config.storage.sync_interval_ms * 1_000_000
        try:
            self.segment = self._new_segment()
            self.last_sync_monotonic_ns = time.monotonic_ns()
            self.ready_event.set()
            while not self.stop_requested.is_set() or not self.events.empty():
                timeout = max(
                    0.001,
                    (sync_ns - (time.monotonic_ns() - self.last_sync_monotonic_ns))
                    / 1_000_000_000,
                )
                try:
                    event = self.events.get(timeout=timeout)
                except queue.Empty:
                    event = None
                if event is not None:
                    self.segment.append(event)
                    self.total_events += 1
                    self.events.task_done()
                now = time.monotonic_ns()
                if now - self.last_sync_monotonic_ns >= sync_ns:
                    self.segment.sync()
                    self.last_sync_monotonic_ns = now
                if self.segment.should_rotate(
                    self.config.storage.segment_seconds,
                    self.config.storage.segment_max_bytes,
                ):
                    self.segment.seal()
                    self.segment = self._new_segment()
            self.segment.seal()
        except BaseException as error:
            self.failure = error
            self.ready_event.set()
            LOGGER.exception("Journal writer stopped unexpectedly")

    def close(self) -> None:
        self.stop_requested.set()
        self.thread.join(timeout=30)
        if self.thread.is_alive():
            raise RuntimeError("journal writer did not stop within 30 seconds")
        if self.failure is not None:
            raise RuntimeError("journal writer failed") from self.failure


class Recorder:
    def __init__(self, config: AppConfig, backend: MidiBackend):
        self.config = config
        self.instance_id = str(uuid.uuid4())
        self.sequence = itertools.count(1)
        self.sequence_lock = threading.Lock()
        self.stop_requested = threading.Event()
        self.journal = JournalPump(config, self.instance_id)
        self.status = StatusFile(config.storage.root / "status" / "recorder.json")
        self.supervisor = DeviceSupervisor(
            backend, config.devices, self._receive, self._lifecycle
        )
        self.last_event_wall_time_ns: int | None = None
        self.reserve_consumed = False
        self.quarantined_segments = 0

    def _receive(
        self, device_id: str, data: bytes, monotonic_ns: int, wall_time_ns: int
    ) -> None:
        if not data:
            return
        try:
            self._append_event(
                device_id, data, "midi", monotonic_ns, wall_time_ns
            )
            self.last_event_wall_time_ns = wall_time_ns
        except Exception:
            LOGGER.critical("Unable to journal incoming MIDI event", exc_info=True)
            self.stop_requested.set()

    def _lifecycle(
        self, device_id: str, kind: str, monotonic_ns: int, wall_time_ns: int
    ) -> None:
        try:
            self._append_event(device_id, b"", kind, monotonic_ns, wall_time_ns)
        except Exception:
            LOGGER.critical("Unable to journal MIDI device lifecycle", exc_info=True)
            self.stop_requested.set()

    def _append_event(
        self,
        device_id: str,
        data: bytes,
        kind: str,
        monotonic_ns: int,
        wall_time_ns: int,
    ) -> None:
        # Sequence assignment and queue insertion form one ordering operation.
        # This prevents a disconnect callback from overtaking the final MIDI byte.
        with self.sequence_lock:
            self.journal.append(
                MidiEvent(
                    sequence=next(self.sequence),
                    monotonic_ns=monotonic_ns,
                    wall_time_ns=wall_time_ns,
                    device_id=device_id,
                    data=data,
                    instance_id=self.instance_id,
                    kind=kind,
                )
            )

    def request_stop(self, *_args: object) -> None:
        self.stop_requested.set()

    def _ensure_reserve(self) -> None:
        reserve = self.config.storage.root / "journal" / ".emergency-reserve"
        reserve_bytes = self.config.storage.reserve_bytes
        if reserve_bytes <= 0:
            return
        reserve.parent.mkdir(parents=True, exist_ok=True)
        if reserve.exists():
            stat = reserve.stat()
            allocated = getattr(stat, "st_blocks", 0) * 512
            if stat.st_size == reserve_bytes and (
                not hasattr(stat, "st_blocks") or allocated >= reserve_bytes
            ):
                self.reserve_consumed = False
                return
            reserve.unlink()
            fsync_directory(reserve.parent)
        if (
            shutil.disk_usage(self.config.storage.root).free
            < self.config.storage.minimum_free_bytes + reserve_bytes
        ):
            self.reserve_consumed = True
            return
        temporary = reserve.with_name(f".{reserve.name}.{uuid.uuid4().hex}.tmp")
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            if hasattr(os, "posix_fallocate"):
                os.posix_fallocate(descriptor, 0, reserve_bytes)
            else:
                remaining = reserve_bytes
                block = b"\0" * min(1024 * 1024, remaining)
                while remaining:
                    written = os.write(descriptor, block[:remaining])
                    if written <= 0:
                        raise OSError("reserve allocation made no progress")
                    remaining -= written
            os.fsync(descriptor)
        except BaseException:
            os.close(descriptor)
            temporary.unlink(missing_ok=True)
            raise
        else:
            os.close(descriptor)
        try:
            os.replace(temporary, reserve)
            fsync_directory(reserve.parent)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        self.reserve_consumed = False

    def _space_status(self) -> tuple[int, bool]:
        free = shutil.disk_usage(self.config.storage.root).free
        low = free < self.config.storage.minimum_free_bytes
        if low:
            reserve = self.config.storage.root / "journal" / ".emergency-reserve"
            if reserve.exists():
                LOGGER.critical("Low storage: releasing emergency reserve")
                reserve.unlink()
                fsync_directory(reserve.parent)
                self.reserve_consumed = True
                free = shutil.disk_usage(self.config.storage.root).free
        reserve = self.config.storage.root / "journal" / ".emergency-reserve"
        if self.config.storage.reserve_bytes > 0 and not reserve.exists():
            self.reserve_consumed = True
        if self.reserve_consumed and (
            free
            >= self.config.storage.minimum_free_bytes
            + self.config.storage.reserve_bytes
        ):
            try:
                self._ensure_reserve()
            except OSError:
                LOGGER.warning("Emergency reserve has not been restored", exc_info=True)
            free = shutil.disk_usage(self.config.storage.root).free
        return free, low or self.reserve_consumed

    def run(self) -> None:
        self.config.storage.root.mkdir(parents=True, exist_ok=True)
        # If the previous process died at ENOSPC, release the reserve before
        # recovery needs directory entries or checksum scratch space.
        self._space_status()
        recovered = recover_open_segments(self.config.storage.root / "journal")
        if recovered:
            LOGGER.warning("Recovered %d interrupted journal segments", len(recovered))
        self.quarantined_segments = len(
            list((self.config.storage.root / "journal").rglob("*.corrupt-*"))
        )
        repaired = repair_missing_checksums(self.config.storage.root / "journal")
        if repaired:
            LOGGER.warning("Repaired %d missing journal checksums", len(repaired))
        try:
            self._ensure_reserve()
        except OSError:
            LOGGER.critical(
                "Unable to allocate the emergency disk reserve; capture will continue",
                exc_info=True,
            )
        self.journal.start()
        ready("Recorder journal is durable; scanning for MIDI inputs")
        try:
            self.supervisor.scan()
            last_status_monotonic_ns = 0
            previous_health: tuple[bool, int] | None = None
            while not self.stop_requested.wait(
                self.config.devices.scan_interval_seconds
            ):
                self.supervisor.scan()
                free_bytes, low_space = self._space_status()
                now = time.monotonic_ns()
                status_due = (
                    now - last_status_monotonic_ns
                    >= self.config.storage.status_interval_seconds * 1_000_000_000
                )
                health = (low_space, self.quarantined_segments)
                if status_due or health != previous_health:
                    state = (
                        "critical"
                        if low_space
                        else "degraded" if self.quarantined_segments else "running"
                    )
                    self.status.write(
                        "recorder",
                        state,
                        instance_id=self.instance_id,
                        connected_devices=self.supervisor.snapshot(),
                        journal_queue_depth=self.journal.events.qsize(),
                        journal_events=self.journal.total_events,
                        last_event_wall_time_ns=self.last_event_wall_time_ns,
                        free_bytes=free_bytes,
                        low_space=low_space,
                        emergency_reserve_consumed=self.reserve_consumed,
                        quarantined_segments=self.quarantined_segments,
                    )
                    last_status_monotonic_ns = now
                    previous_health = health
                watchdog(
                    f"Recording; {len(self.supervisor.active)} MIDI input(s); "
                    f"{free_bytes // (1024 * 1024)} MiB free"
                )
                if self.journal.failure is not None:
                    raise RuntimeError("journal writer failed") from self.journal.failure
        finally:
            stopping("Closing MIDI inputs and sealing journal")
            self.supervisor.close()
            self.journal.close()
            self.status.write(
                "recorder",
                "stopped",
                instance_id=self.instance_id,
                journal_events=self.journal.total_events,
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Record raw MIDI durably")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("/etc/midi-archiver/config.toml"),
    )
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None, backend: MidiBackend | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, arguments.log_level.upper()),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    recorder = Recorder(load_config(arguments.config), backend or RtMidiBackend())
    signal.signal(signal.SIGINT, recorder.request_stop)
    signal.signal(signal.SIGTERM, recorder.request_stop)
    try:
        recorder.run()
    except Exception:
        LOGGER.exception("Recorder terminated due to a fatal error")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
