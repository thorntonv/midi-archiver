from __future__ import annotations

import hashlib
import json
import logging
import os
import struct
import time
import uuid
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Iterator

from .atomic import durable_mkdir, fsync_directory, replace_bytes
from .model import MidiEvent


MAGIC = b"MARCJNL2"
VERSION = 2
HEADER_PREFIX = struct.Struct(">8sII")
CRC = struct.Struct(">I")
FRAME_LENGTH = struct.Struct(">I")
EVENT_PREFIX = struct.Struct(">BQQQH")
MESSAGE_LENGTH = struct.Struct(">H")
MAX_FRAME_LENGTH = 1_048_576
EVENT_KINDS = {"midi": 1, "device_connected": 2, "device_disconnected": 3}
EVENT_KIND_NAMES = {value: key for key, value in EVENT_KINDS.items()}
LOGGER = logging.getLogger(__name__)


class JournalError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class JournalHeader:
    instance_id: str
    boot_id: str
    created_wall_time_ns: int
    created_monotonic_ns: int

    def encode(self) -> bytes:
        body = json.dumps(
            {
                "instance_id": self.instance_id,
                "boot_id": self.boot_id,
                "created_wall_time_ns": self.created_wall_time_ns,
                "created_monotonic_ns": self.created_monotonic_ns,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return HEADER_PREFIX.pack(MAGIC, VERSION, len(body)) + body + CRC.pack(
            zlib.crc32(body)
        )

    @classmethod
    def decode_from(cls, source: BinaryIO) -> tuple["JournalHeader", int]:
        prefix = source.read(HEADER_PREFIX.size)
        if len(prefix) != HEADER_PREFIX.size:
            raise JournalError("incomplete journal header")
        magic, version, length = HEADER_PREFIX.unpack(prefix)
        if magic != MAGIC:
            raise JournalError("not a MIDI Archiver v2 journal")
        if version != VERSION:
            raise JournalError(f"unsupported journal version {version}")
        if length > MAX_FRAME_LENGTH:
            raise JournalError("journal header is unreasonably large")
        body = source.read(length)
        checksum = source.read(CRC.size)
        if len(body) != length or len(checksum) != CRC.size:
            raise JournalError("incomplete journal header")
        if CRC.unpack(checksum)[0] != zlib.crc32(body):
            raise JournalError("journal header checksum mismatch")
        decoded = json.loads(body)
        return (
            cls(
                instance_id=decoded["instance_id"],
                boot_id=decoded["boot_id"],
                created_wall_time_ns=int(decoded["created_wall_time_ns"]),
                created_monotonic_ns=int(decoded["created_monotonic_ns"]),
            ),
            HEADER_PREFIX.size + length + CRC.size,
        )


def current_boot_id() -> str:
    path = Path("/proc/sys/kernel/random/boot_id")
    try:
        return path.read_text(encoding="ascii").strip()
    except OSError:
        return f"non-linux-{uuid.uuid4()}"


def encode_event(event: MidiEvent) -> bytes:
    device = event.device_id.encode("utf-8")
    if len(device) > 65_535 or len(event.data) > 65_535:
        raise ValueError("device identifier or MIDI message is too large")
    try:
        event_kind = EVENT_KINDS[event.kind]
    except KeyError as error:
        raise ValueError(f"unknown journal event kind: {event.kind}") from error
    payload = (
        EVENT_PREFIX.pack(
            event_kind,
            event.sequence,
            event.monotonic_ns,
            event.wall_time_ns,
            len(device),
        )
        + device
        + MESSAGE_LENGTH.pack(len(event.data))
        + event.data
    )
    return FRAME_LENGTH.pack(len(payload)) + payload + CRC.pack(zlib.crc32(payload))


def write_all(output: BinaryIO, data: bytes) -> None:
    remaining = memoryview(data)
    while remaining:
        written = output.write(remaining)
        if written is None or written <= 0:
            raise OSError("journal write made no progress")
        remaining = remaining[written:]


def decode_event(payload: bytes, instance_id: str) -> MidiEvent:
    if len(payload) < EVENT_PREFIX.size + MESSAGE_LENGTH.size:
        raise JournalError("event frame is too short")
    kind_value, sequence, monotonic_ns, wall_time_ns, device_length = EVENT_PREFIX.unpack_from(payload)
    try:
        kind = EVENT_KIND_NAMES[kind_value]
    except KeyError as error:
        raise JournalError(f"unknown journal event kind {kind_value}") from error
    device_start = EVENT_PREFIX.size
    device_end = device_start + device_length
    if device_end + MESSAGE_LENGTH.size > len(payload):
        raise JournalError("event frame has an invalid device identifier length")
    device_id = payload[device_start:device_end].decode("utf-8")
    message_length = MESSAGE_LENGTH.unpack_from(payload, device_end)[0]
    message_start = device_end + MESSAGE_LENGTH.size
    message_end = message_start + message_length
    if message_end != len(payload):
        raise JournalError("event frame has an invalid MIDI message length")
    return MidiEvent(
        sequence=sequence,
        monotonic_ns=monotonic_ns,
        wall_time_ns=wall_time_ns,
        device_id=device_id,
        data=payload[message_start:message_end],
        instance_id=instance_id,
        kind=kind,
    )


class SegmentWriter:
    def __init__(self, root: Path, instance_id: str, boot_id: str | None = None):
        self.root = root
        self.instance_id = instance_id
        now = datetime.now(timezone.utc)
        directory = root / now.strftime("%Y/%m/%d")
        durable_mkdir(directory)
        unique = uuid.uuid4().hex
        stem = f"{now.strftime('%Y%m%dT%H%M%S.%fZ')}-{unique}"
        self.open_path = directory / f"{stem}.mjr.open"
        self.sealed_path = directory / f"{stem}.mjr"
        self.header = JournalHeader(
            instance_id=instance_id,
            boot_id=boot_id or current_boot_id(),
            created_wall_time_ns=time.time_ns(),
            created_monotonic_ns=time.monotonic_ns(),
        )
        self.output = self.open_path.open("xb", buffering=0)
        write_all(self.output, self.header.encode())
        self.sync()
        fsync_directory(directory)
        self.created_monotonic_ns = time.monotonic_ns()
        self.event_count = 0
        self.closed = False

    @property
    def size(self) -> int:
        return self.output.tell()

    def append(self, event: MidiEvent) -> None:
        if self.closed:
            raise JournalError("cannot append to a closed segment")
        if self.event_count == 0:
            self.created_monotonic_ns = time.monotonic_ns()
        write_all(self.output, encode_event(event))
        self.event_count += 1

    def sync(self) -> None:
        self.output.flush()
        if hasattr(os, "fdatasync"):
            os.fdatasync(self.output.fileno())
        else:
            os.fsync(self.output.fileno())

    def should_rotate(self, segment_seconds: float, max_bytes: int) -> bool:
        return self.event_count > 0 and (
            time.monotonic_ns() - self.created_monotonic_ns
            >= int(segment_seconds * 1_000_000_000)
            or self.size >= max_bytes
        )

    def seal(self) -> Path:
        if self.closed:
            return self.sealed_path
        self.sync()
        self.output.close()
        os.replace(self.open_path, self.sealed_path)
        fsync_directory(self.sealed_path.parent)
        write_checksum(self.sealed_path)
        self.closed = True
        return self.sealed_path

    def close(self) -> Path:
        return self.seal()


def write_checksum(path: Path) -> Path:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    checksum_path = path.with_suffix(path.suffix + ".sha256")
    replace_bytes(
        checksum_path,
        f"{digest.hexdigest()}  {path.name}\n".encode("ascii"),
    )
    return checksum_path


def scan_frames(
    source: BinaryIO, header: JournalHeader, stop_on_error: bool = False
) -> Iterator[tuple[MidiEvent, int]]:
    while True:
        frame_start = source.tell()
        length_bytes = source.read(FRAME_LENGTH.size)
        if not length_bytes:
            return
        if len(length_bytes) != FRAME_LENGTH.size:
            if stop_on_error:
                return
            raise JournalError(f"incomplete frame length at byte {frame_start}")
        length = FRAME_LENGTH.unpack(length_bytes)[0]
        if length > MAX_FRAME_LENGTH:
            if stop_on_error:
                return
            raise JournalError(f"invalid frame length at byte {frame_start}")
        payload = source.read(length)
        checksum = source.read(CRC.size)
        if len(payload) != length or len(checksum) != CRC.size:
            if stop_on_error:
                return
            raise JournalError(f"incomplete frame at byte {frame_start}")
        if CRC.unpack(checksum)[0] != zlib.crc32(payload):
            if stop_on_error:
                return
            raise JournalError(f"frame checksum mismatch at byte {frame_start}")
        try:
            event = decode_event(payload, header.instance_id)
        except (JournalError, UnicodeDecodeError):
            if stop_on_error:
                return
            raise
        yield event, source.tell()


def read_segment(path: Path) -> Iterator[MidiEvent]:
    with path.open("rb") as source:
        header, _ = JournalHeader.decode_from(source)
        for event, _ in scan_frames(source, header):
            yield event


def validate_segment(path: Path) -> tuple[JournalHeader, int]:
    with path.open("rb") as source:
        header, _ = JournalHeader.decode_from(source)
        count = sum(1 for _ in scan_frames(source, header))
    return header, count


def recover_open_segment(path: Path) -> Path:
    with path.open("r+b", buffering=0) as source:
        header, valid_offset = JournalHeader.decode_from(source)
        for _, valid_offset in scan_frames(source, header, stop_on_error=True):
            pass
        source.seek(0, os.SEEK_END)
        if source.tell() != valid_offset:
            source.truncate(valid_offset)
        source.flush()
        os.fsync(source.fileno())
    recovered = path.with_name(path.name.removesuffix(".open") + ".recovered")
    if recovered.exists():
        recovered = recovered.with_name(f"{recovered.name}-{uuid.uuid4().hex}")
    os.replace(path, recovered)
    fsync_directory(recovered.parent)
    write_checksum(recovered)
    return recovered


def recover_open_segments(root: Path) -> list[Path]:
    recovered: list[Path] = []
    if not root.exists():
        return recovered
    for path in sorted(root.rglob("*.mjr.open")):
        try:
            recovered.append(recover_open_segment(path))
        except (JournalError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
            quarantined = path.with_name(
                f"{path.name.removesuffix('.open')}.corrupt-{uuid.uuid4().hex}"
            )
            os.replace(path, quarantined)
            fsync_directory(quarantined.parent)
            LOGGER.critical(
                "Quarantined unreadable open journal %s as %s: %s",
                path,
                quarantined,
                error,
            )
    return recovered


def repair_missing_checksums(root: Path) -> list[Path]:
    repaired: list[Path] = []
    for path in sealed_segments(root):
        checksum_path = path.with_suffix(path.suffix + ".sha256")
        if checksum_path.exists():
            continue
        try:
            validate_segment(path)
        except JournalError:
            LOGGER.critical(
                "Sealed journal is invalid and cannot receive a checksum: %s",
                path,
                exc_info=True,
            )
            continue
        write_checksum(path)
        repaired.append(path)
    return repaired


def sealed_segments(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(
        path
        for path in root.rglob("*.mjr*")
        if path.is_file()
        and ".corrupt-" not in path.name
        and not path.name.endswith((".open", ".sha256", ".tmp"))
    )


def segment_order(path: Path) -> tuple[str, int, str]:
    with path.open("rb") as source:
        header, _ = JournalHeader.decode_from(source)
    return header.instance_id, header.created_monotonic_ns, str(path)
