from __future__ import annotations

import struct
from pathlib import Path

from .atomic import replace_bytes
from .model import MidiEvent, Session


TICKS_PER_QUARTER = 480
TEMPO_MICROSECONDS = 500_000
NANOSECONDS_PER_TICK = TEMPO_MICROSECONDS * 1000 / TICKS_PER_QUARTER


def variable_length(value: int) -> bytes:
    if value < 0:
        raise ValueError("MIDI delta time cannot be negative")
    output = [value & 0x7F]
    value >>= 7
    while value:
        output.append(0x80 | (value & 0x7F))
        value >>= 7
    return bytes(reversed(output))


def _smf_event(data: bytes) -> bytes | None:
    if not data:
        return None
    status = data[0]
    if 0x80 <= status <= 0xEF:
        return data
    if status in (0xF0, 0xF7):
        body = data[1:]
        return bytes([status]) + variable_length(len(body)) + body
    return None


def encode_midi(events: tuple[MidiEvent, ...]) -> bytes:
    track = bytearray()
    track.extend(b"\x00\xff\x51\x03\x07\xa1\x20")
    origin: int | None = None
    last_tick = 0
    for event in events:
        encoded = _smf_event(event.data)
        if encoded is None:
            continue
        if origin is None:
            origin = event.monotonic_ns
        tick = max(0, round((event.monotonic_ns - origin) / NANOSECONDS_PER_TICK))
        track.extend(variable_length(max(0, tick - last_tick)))
        track.extend(encoded)
        last_tick = tick
    track.extend(b"\x00\xff\x2f\x00")
    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, TICKS_PER_QUARTER)
    return header + b"MTrk" + struct.pack(">I", len(track)) + track


def export_session(session: Session, root: Path) -> Path:
    from datetime import datetime, timezone

    start = datetime.fromtimestamp(
        session.start_wall_time_ns / 1_000_000_000, tz=timezone.utc
    )
    path = root / start.strftime("%Y/%m/%d") / f"{session.session_id}.mid"
    replace_bytes(path, encode_midi(session.events), mode=0o640)
    return path
