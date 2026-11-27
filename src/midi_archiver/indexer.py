from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

from .catalog import Catalog
from .config import load_config
from .journal import read_segment, sealed_segments, segment_order, validate_segment
from .midi_export import export_session
from .model import Session
from .sessionizer import StreamingSessionizer
from .status import StatusFile


LOGGER = logging.getLogger(__name__)


def index(config_path: Path, rebuild: bool = False) -> tuple[int, int]:
    config = load_config(config_path)
    root = config.storage.root
    status = StatusFile(root / "status" / "indexer.json")
    catalog_path = root / "catalog" / "catalog.sqlite3"
    indexed_files = 0
    indexed_sessions = 0
    generated_session_ids: set[str] = set()
    stale_files: list[Path] = []
    with Catalog(catalog_path) as catalog:
        if rebuild:
            catalog.reset_index_state()
        processed = catalog.processed_paths()
        sessionizer = StreamingSessionizer(
            config.sessions.inactivity_seconds, catalog.load_states()
        )

        def save(session: Session) -> None:
            nonlocal indexed_sessions
            midi_path = export_session(session, root / "exports" / "midi")
            catalog.upsert_session(session, midi_path)
            generated_session_ids.add(session.session_id)
            indexed_sessions += 1

        try:
            candidates = [
                path
                for path in sealed_segments(root / "journal")
                if str(path.resolve()) not in processed
            ]
            for path in sorted(candidates, key=segment_order):
                resolved = str(path.resolve())
                header, _ = validate_segment(path)
                for event in read_segment(path):
                    for session in sessionizer.feed(event):
                        save(session)
                if ".mjr.recovered" in path.name:
                    for session in sessionizer.finalize_instance(header.instance_id):
                        save(session)
                catalog.mark_processed(path)
                indexed_files += 1
            for session in sessionizer.finalize_idle(time.time_ns()):
                save(session)
            for state in sessionizer.states.values():
                catalog.save_state(state)
            if rebuild:
                stale_files = catalog.prune_sessions(generated_session_ids)
            catalog.commit()
        except BaseException:
            catalog.rollback()
            status.write(
                "indexer",
                "failed",
                indexed_files=indexed_files,
                indexed_sessions=indexed_sessions,
            )
            raise
    for stale in stale_files:
        try:
            resolved = stale.resolve()
            if resolved.is_relative_to((root / "exports").resolve()):
                resolved.unlink(missing_ok=True)
        except OSError:
            LOGGER.warning("Unable to remove stale derived export: %s", stale)
    status.write(
        "indexer",
        "healthy",
        indexed_files=indexed_files,
        indexed_sessions=indexed_sessions,
    )
    return indexed_files, indexed_sessions


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Derive MIDI sessions")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("/etc/midi-archiver/config.toml"),
    )
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="replay all raw journals while retaining titles, notes, and favorites",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, arguments.log_level.upper()),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        files, sessions = index(arguments.config, rebuild=arguments.rebuild)
        LOGGER.info("Indexed %d journal(s), produced %d session(s)", files, sessions)
    except Exception:
        LOGGER.exception("Indexing failed")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
