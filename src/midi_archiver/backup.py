from __future__ import annotations

import argparse
import logging
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from .catalog import Catalog
from .config import AppConfig, load_config
from .status import StatusFile


LOGGER = logging.getLogger(__name__)


def ensure_catalog_snapshot(config: AppConfig) -> Path | None:
    catalog_path = config.storage.root / "catalog" / "catalog.sqlite3"
    if not catalog_path.exists():
        return None
    snapshots = config.storage.root / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    existing = sorted(snapshots.glob("catalog-*.sqlite3"))
    if existing:
        age_seconds = time.time() - existing[-1].stat().st_mtime
        if age_seconds < 24 * 3600:
            return existing[-1]
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = snapshots / f"catalog-{timestamp}.sqlite3"
    with Catalog(catalog_path, readonly=True) as catalog:
        catalog.snapshot(destination)
    return destination


def _remote_child(remote: str, child: str) -> str:
    return f"{remote.rstrip('/')}/{child}"


def _copy(
    config: AppConfig,
    source: Path,
    destination: str,
    include_only: str | None = None,
) -> None:
    if not source.exists():
        return
    command = [
        config.backup.rclone,
        "copy",
        str(source),
        destination,
        "--immutable",
    ]
    if include_only:
        command.extend(["--include", include_only, "--exclude", "**"])
    else:
        command.extend(
            [
                "--exclude",
                "*.open",
                "--exclude",
                "*.tmp*",
                "--exclude",
                ".emergency-reserve",
                "--exclude",
                "**/*.corrupt-*",
            ]
        )
    command.extend([
        "--transfers",
        "2",
        "--checkers",
        "4",
        "--retries",
        "3",
        "--low-level-retries",
        "10",
        "--contimeout",
        "15s",
        "--timeout",
        "2m",
        "--stats-one-line",
        "--log-level",
        "INFO",
    ])
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=config.backup.timeout_seconds,
        check=False,
    )
    if completed.stdout.strip():
        LOGGER.info("rclone: %s", completed.stdout.strip())
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(
            f"rclone copy to {destination} failed with exit code "
            f"{completed.returncode}: {detail[-2000:]}"
        )


def backup(config_path: Path) -> None:
    config = load_config(config_path)
    status = StatusFile(config.storage.root / "status" / "backup.json")
    if not config.backup.remote:
        status.write("backup", "not_configured")
        LOGGER.info("Backup is not configured; capture is unaffected")
        return
    started = time.time_ns()
    try:
        snapshot = ensure_catalog_snapshot(config)
        _copy(
            config,
            config.storage.root / "journal",
            _remote_child(config.backup.remote, "journal"),
        )
        _copy(
            config,
            config.storage.root / "journal",
            _remote_child(config.backup.remote, "quarantine"),
            include_only="**/*.corrupt-*",
        )
        _copy(
            config,
            config.storage.root / "exports" / "midi",
            _remote_child(config.backup.remote, "midi"),
        )
        if snapshot is not None:
            _copy(
                config,
                config.storage.root / "snapshots",
                _remote_child(config.backup.remote, "snapshots"),
            )
            snapshots = sorted(
                (config.storage.root / "snapshots").glob("catalog-*.sqlite3")
            )
            for old_snapshot in snapshots[: -config.backup.local_snapshot_count]:
                old_snapshot.unlink()
    except Exception as error:
        status.write(
            "backup",
            "failed",
            started_wall_time_ns=started,
            error=str(error),
        )
        raise
    status.write(
        "backup",
        "healthy",
        started_wall_time_ns=started,
        completed_wall_time_ns=time.time_ns(),
        remote=config.backup.remote.split(":", 1)[0] + ":",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Copy immutable archives to B2")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("/etc/midi-archiver/config.toml"),
    )
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, arguments.log_level.upper()),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        backup(arguments.config)
    except Exception:
        LOGGER.exception("Backup failed; capture is unaffected and the timer will retry")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
