from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MidiEvent:
    sequence: int
    monotonic_ns: int
    wall_time_ns: int
    device_id: str
    data: bytes
    instance_id: str = ""
    kind: str = "midi"

    @property
    def status(self) -> int:
        return self.data[0] if self.data else -1

    @property
    def command(self) -> int:
        return self.status & 0xF0 if 0x80 <= self.status <= 0xEF else self.status

    @property
    def channel(self) -> int | None:
        return self.status & 0x0F if 0x80 <= self.status <= 0xEF else None

    @property
    def is_note_on(self) -> bool:
        return (
            len(self.data) >= 3
            and self.command == 0x90
            and self.data[2] > 0
        )

    @property
    def is_note_off(self) -> bool:
        return (
            len(self.data) >= 3
            and (
                self.command == 0x80
                or (self.command == 0x90 and self.data[2] == 0)
            )
        )

    @property
    def is_session_housekeeping(self) -> bool:
        return self.kind == "midi" and self.status in (
            0xF1,  # MIDI Time Code quarter frame
            0xF8,  # clock
            0xFA,  # start
            0xFB,  # continue
            0xFC,  # stop
            0xFE,  # active sense
        )


@dataclass(frozen=True, slots=True)
class Session:
    session_id: str
    instance_id: str
    device_id: str
    start_sequence: int
    end_sequence: int
    start_wall_time_ns: int
    end_wall_time_ns: int
    event_count: int
    note_count: int
    complete: bool
    events: tuple[MidiEvent, ...]
