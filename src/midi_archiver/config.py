from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class StorageConfig:
    root: Path = Path("/var/lib/midi-archiver")
    sync_interval_ms: int = 100
    segment_seconds: int = 900
    segment_max_bytes: int = 16 * 1024 * 1024
    minimum_free_bytes: int = 1024 * 1024 * 1024
    reserve_bytes: int = 128 * 1024 * 1024
    status_interval_seconds: int = 30


@dataclass(frozen=True, slots=True)
class DeviceConfig:
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = (r"^Midi Through",)
    scan_interval_seconds: float = 2.0
    periodic_reopen_seconds: int = 3600
    reopen_only_after_idle_seconds: int = 30


@dataclass(frozen=True, slots=True)
class SessionConfig:
    inactivity_seconds: int = 120


@dataclass(frozen=True, slots=True)
class WebConfig:
    bind: str = "0.0.0.0"
    port: int = 8080
    auth_username: str = "midi"
    auth_password_file: Path | None = Path("/etc/midi-archiver/web-password")
    maximum_connections: int = 32
    maximum_connections_per_client: int = 4
    request_timeout_seconds: int = 15


@dataclass(frozen=True, slots=True)
class PreviewConfig:
    fluidsynth: str = "/usr/bin/fluidsynth"
    soundfont: Path = Path("/usr/share/sounds/sf2/FluidR3_GM.sf2")
    sample_rate: int = 44_100
    maximum_session_seconds: int = 3600
    maximum_cache_bytes: int = 2 * 1024 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class BackupConfig:
    rclone: str = "/usr/bin/rclone"
    remote: str = ""
    timeout_seconds: int = 900
    local_snapshot_count: int = 7


@dataclass(frozen=True, slots=True)
class AppConfig:
    storage: StorageConfig = field(default_factory=StorageConfig)
    devices: DeviceConfig = field(default_factory=DeviceConfig)
    sessions: SessionConfig = field(default_factory=SessionConfig)
    web: WebConfig = field(default_factory=WebConfig)
    preview: PreviewConfig = field(default_factory=PreviewConfig)
    backup: BackupConfig = field(default_factory=BackupConfig)


def _path(value: object, default: Path) -> Path:
    return Path(str(value)).expanduser() if value is not None else default


def _optional_path(value: object) -> Path | None:
    return Path(str(value)).expanduser() if value else None


def load_config(path: Path) -> AppConfig:
    with path.open("rb") as source:
        document = tomllib.load(source)
    storage = document.get("storage", {})
    devices = document.get("devices", {})
    sessions = document.get("sessions", {})
    web = document.get("web", {})
    preview = document.get("preview", {})
    backup = document.get("backup", {})
    config = AppConfig(
        storage=StorageConfig(
            root=_path(storage.get("root"), StorageConfig().root),
            sync_interval_ms=int(
                storage.get("sync_interval_ms", StorageConfig().sync_interval_ms)
            ),
            segment_seconds=int(
                storage.get("segment_seconds", StorageConfig().segment_seconds)
            ),
            segment_max_bytes=int(
                storage.get("segment_max_bytes", StorageConfig().segment_max_bytes)
            ),
            minimum_free_bytes=int(
                storage.get("minimum_free_bytes", StorageConfig().minimum_free_bytes)
            ),
            reserve_bytes=int(
                storage.get("reserve_bytes", StorageConfig().reserve_bytes)
            ),
            status_interval_seconds=int(
                storage.get(
                    "status_interval_seconds",
                    StorageConfig().status_interval_seconds,
                )
            ),
        ),
        devices=DeviceConfig(
            include=tuple(str(value) for value in devices.get("include", [])),
            exclude=tuple(
                str(value)
                for value in devices.get("exclude", DeviceConfig().exclude)
            ),
            scan_interval_seconds=float(
                devices.get(
                    "scan_interval_seconds", DeviceConfig().scan_interval_seconds
                )
            ),
            periodic_reopen_seconds=int(
                devices.get(
                    "periodic_reopen_seconds", DeviceConfig().periodic_reopen_seconds
                )
            ),
            reopen_only_after_idle_seconds=int(
                devices.get(
                    "reopen_only_after_idle_seconds",
                    DeviceConfig().reopen_only_after_idle_seconds,
                )
            ),
        ),
        sessions=SessionConfig(
            inactivity_seconds=int(
                sessions.get("inactivity_seconds", SessionConfig().inactivity_seconds)
            )
        ),
        web=WebConfig(
            bind=str(web.get("bind", WebConfig().bind)),
            port=int(web.get("port", WebConfig().port)),
            auth_username=str(
                web.get("auth_username", WebConfig().auth_username)
            ),
            auth_password_file=_optional_path(
                web.get("auth_password_file", WebConfig().auth_password_file)
            ),
            maximum_connections=int(
                web.get("maximum_connections", WebConfig().maximum_connections)
            ),
            maximum_connections_per_client=int(
                web.get(
                    "maximum_connections_per_client",
                    WebConfig().maximum_connections_per_client,
                )
            ),
            request_timeout_seconds=int(
                web.get(
                    "request_timeout_seconds",
                    WebConfig().request_timeout_seconds,
                )
            ),
        ),
        preview=PreviewConfig(
            fluidsynth=str(preview.get("fluidsynth", PreviewConfig().fluidsynth)),
            soundfont=_path(preview.get("soundfont"), PreviewConfig().soundfont),
            sample_rate=int(
                preview.get("sample_rate", PreviewConfig().sample_rate)
            ),
            maximum_session_seconds=int(
                preview.get(
                    "maximum_session_seconds",
                    PreviewConfig().maximum_session_seconds,
                )
            ),
            maximum_cache_bytes=int(
                preview.get(
                    "maximum_cache_bytes", PreviewConfig().maximum_cache_bytes
                )
            ),
        ),
        backup=BackupConfig(
            rclone=str(backup.get("rclone", BackupConfig().rclone)),
            remote=str(backup.get("remote", BackupConfig().remote)),
            timeout_seconds=int(
                backup.get("timeout_seconds", BackupConfig().timeout_seconds)
            ),
            local_snapshot_count=int(
                backup.get(
                    "local_snapshot_count", BackupConfig().local_snapshot_count
                )
            ),
        ),
    )
    checks = (
        (config.storage.sync_interval_ms > 0, "storage.sync_interval_ms must be positive"),
        (config.storage.segment_seconds > 0, "storage.segment_seconds must be positive"),
        (config.storage.segment_max_bytes >= 4096, "storage.segment_max_bytes is too small"),
        (config.storage.minimum_free_bytes >= 0, "storage.minimum_free_bytes cannot be negative"),
        (config.storage.reserve_bytes >= 0, "storage.reserve_bytes cannot be negative"),
        (config.storage.status_interval_seconds > 0, "storage.status_interval_seconds must be positive"),
        (config.devices.scan_interval_seconds > 0, "devices.scan_interval_seconds must be positive"),
        (config.devices.periodic_reopen_seconds >= 0, "devices.periodic_reopen_seconds cannot be negative"),
        (config.devices.reopen_only_after_idle_seconds >= 0, "devices.reopen_only_after_idle_seconds cannot be negative"),
        (config.sessions.inactivity_seconds > 0, "sessions.inactivity_seconds must be positive"),
        (1 <= config.web.port <= 65_535, "web.port is invalid"),
        (1 <= config.web.maximum_connections <= 256, "web.maximum_connections must be between 1 and 256"),
        (1 <= config.web.maximum_connections_per_client <= config.web.maximum_connections, "web.maximum_connections_per_client is invalid"),
        (1 <= config.web.request_timeout_seconds <= 300, "web.request_timeout_seconds must be between 1 and 300"),
        (bool(config.web.auth_username), "web.auth_username cannot be empty"),
        (8_000 <= config.preview.sample_rate <= 192_000, "preview.sample_rate is invalid"),
        (config.preview.maximum_session_seconds > 0, "preview.maximum_session_seconds must be positive"),
        (config.preview.maximum_cache_bytes > 0, "preview.maximum_cache_bytes must be positive"),
        (config.backup.timeout_seconds > 0, "backup.timeout_seconds must be positive"),
        (config.backup.local_snapshot_count >= 1, "backup.local_snapshot_count must be at least one"),
    )
    for valid, message in checks:
        if not valid:
            raise ValueError(message)
    return config
