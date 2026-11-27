from __future__ import annotations

import argparse
import hashlib
import logging
from pathlib import Path

from .catalog import Catalog
from .config import load_config
from .journal import sealed_segments, validate_segment, write_checksum
from .status import StatusFile


LOGGER = logging.getLogger(__name__)


def verify_checksum(path: Path) -> None:
    checksum_path = path.with_suffix(path.suffix + ".sha256")
    if not checksum_path.exists():
        raise RuntimeError(f"missing checksum: {checksum_path}")
    expected_line = checksum_path.read_text(encoding="ascii").strip()
    expected, _, expected_name = expected_line.partition("  ")
    if expected_name != path.name or len(expected) != 64:
        raise RuntimeError(f"malformed checksum file: {checksum_path}")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise RuntimeError(f"checksum mismatch: {path}")


def verify(config_path: Path, repair_missing_checksums: bool = False) -> dict[str, int]:
    config = load_config(config_path)
    segments = sealed_segments(config.storage.root / "journal")
    events = 0
    for path in segments:
        _, count = validate_segment(path)
        events += count
        checksum_path = path.with_suffix(path.suffix + ".sha256")
        if repair_missing_checksums and not checksum_path.exists():
            write_checksum(path)
        verify_checksum(path)
    catalog_path = config.storage.root / "catalog" / "catalog.sqlite3"
    sessions = 0
    if catalog_path.exists():
        with Catalog(catalog_path, readonly=True) as catalog:
            result = catalog.integrity_check()
            if result != "ok":
                raise RuntimeError(f"catalog integrity check failed: {result}")
            offset = 0
            while True:
                rows = catalog.list_sessions(limit=500, offset=offset)
                if not rows:
                    break
                sessions += len(rows)
                for row in rows:
                    if not Path(row["midi_path"]).is_file():
                        raise RuntimeError(
                            f"session {row['session_id']} is missing its MIDI export"
                        )
                offset += len(rows)
    return {"segments": len(segments), "events": events, "sessions_checked": sessions}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verify the local MIDI archive")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("/etc/midi-archiver/config.toml"),
    )
    parser.add_argument("--repair-missing-checksums", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, arguments.log_level.upper()),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = load_config(arguments.config)
    status = StatusFile(config.storage.root / "status" / "verify.json")
    try:
        result = verify(arguments.config, arguments.repair_missing_checksums)
    except Exception as error:
        status.write("verify", "failed", error=str(error))
        LOGGER.exception("Archive verification failed")
        return 1
    status.write("verify", "healthy", **result)
    LOGGER.info("Archive verification passed: %s", result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
