from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Iterable

from .model import MidiEvent, Session


def _event_to_dict(event: MidiEvent) -> dict[str, object]:
    return {
        "sequence": event.sequence,
        "monotonic_ns": event.monotonic_ns,
        "wall_time_ns": event.wall_time_ns,
        "device_id": event.device_id,
        "data": event.data.hex(),
        "instance_id": event.instance_id,
        "kind": event.kind,
    }


def _event_from_dict(value: dict[str, object]) -> MidiEvent:
    return MidiEvent(
        sequence=int(value["sequence"]),
        monotonic_ns=int(value["monotonic_ns"]),
        wall_time_ns=int(value["wall_time_ns"]),
        device_id=str(value["device_id"]),
        data=bytes.fromhex(str(value["data"])),
        instance_id=str(value["instance_id"]),
        kind=str(value.get("kind", "midi")),
    )


@dataclass(slots=True)
class SessionState:
    instance_id: str
    device_id: str
    pending: list[MidiEvent] = field(default_factory=list)
    current: list[MidiEvent] = field(default_factory=list)
    pressed: set[tuple[int, int]] = field(default_factory=set)
    sustain_channels: set[int] = field(default_factory=set)
    sostenuto_channels: set[int] = field(default_factory=set)
    note_count: int = 0

    @property
    def last_event(self) -> MidiEvent | None:
        events = self.current or self.pending
        return events[-1] if events else None

    @property
    def acoustically_active(self) -> bool:
        return bool(
            self.pressed or self.sustain_channels or self.sostenuto_channels
        )

    def to_json(self) -> str:
        return json.dumps(
            {
                "instance_id": self.instance_id,
                "device_id": self.device_id,
                "pending": [_event_to_dict(event) for event in self.pending],
                "current": [_event_to_dict(event) for event in self.current],
                "pressed": sorted([list(value) for value in self.pressed]),
                "sustain_channels": sorted(self.sustain_channels),
                "sostenuto_channels": sorted(self.sostenuto_channels),
                "note_count": self.note_count,
            },
            separators=(",", ":"),
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, value: str) -> "SessionState":
        decoded = json.loads(value)
        return cls(
            instance_id=decoded["instance_id"],
            device_id=decoded["device_id"],
            pending=[_event_from_dict(event) for event in decoded["pending"]],
            current=[_event_from_dict(event) for event in decoded["current"]],
            pressed={tuple(item) for item in decoded["pressed"]},
            sustain_channels=set(decoded["sustain_channels"]),
            sostenuto_channels=set(decoded["sostenuto_channels"]),
            note_count=int(decoded["note_count"]),
        )


class StreamingSessionizer:
    def __init__(
        self,
        inactivity_seconds: float,
        states: Iterable[SessionState] = (),
        maximum_active_gap_seconds: float = 6 * 3600,
    ):
        self.inactivity_ns = int(inactivity_seconds * 1_000_000_000)
        self.maximum_active_gap_ns = int(
            maximum_active_gap_seconds * 1_000_000_000
        )
        self.states = {
            (state.instance_id, state.device_id): state for state in states
        }

    def feed(self, event: MidiEvent) -> list[Session]:
        # Preserve real-time transport/active-sense bytes in the raw journal, but
        # never let high-rate housekeeping traffic keep a musical session alive.
        if event.is_session_housekeeping:
            return []
        key = (event.instance_id, event.device_id)
        state = self.states.setdefault(
            key, SessionState(event.instance_id, event.device_id)
        )
        completed: list[Session] = []
        if event.kind == "device_connected":
            state.pending.clear()
            state.pressed.clear()
            state.sustain_channels.clear()
            state.sostenuto_channels.clear()
            return completed
        if event.kind == "device_disconnected":
            if state.current:
                state.current.append(event)
                completed.append(self._finish(state, complete=False))
            else:
                state.pending.clear()
                state.pressed.clear()
                state.sustain_channels.clear()
                state.sostenuto_channels.clear()
            return completed
        last = state.last_event
        if last is not None:
            gap = event.monotonic_ns - last.monotonic_ns
            if state.current and (
                (not state.acoustically_active and gap >= self.inactivity_ns)
                or gap >= self.maximum_active_gap_ns
                or event.monotonic_ns - state.current[0].monotonic_ns
                >= self.maximum_active_gap_ns
            ):
                completed.append(
                    self._finish(
                        state,
                        complete=not state.acoustically_active,
                    )
                )
            elif state.pending and gap >= self.inactivity_ns:
                state.pending.clear()

        if state.current:
            state.current.append(event)
        else:
            state.pending.append(event)

        self._apply_message(state, event)
        if event.is_note_on:
            if not state.current:
                state.current = state.pending
                state.pending = []
            state.note_count += 1
        return completed

    def finalize_idle(self, wall_time_ns: int) -> list[Session]:
        sessions: list[Session] = []
        for state in self.states.values():
            last = state.last_event
            if last is None:
                continue
            age = wall_time_ns - last.wall_time_ns
            if state.current and age >= self.maximum_active_gap_ns:
                sessions.append(
                    self._finish(state, complete=not state.acoustically_active)
                )
            elif state.current and (
                not state.acoustically_active and age >= self.inactivity_ns
            ):
                sessions.append(self._finish(state, complete=True))
            elif state.pending and wall_time_ns - last.wall_time_ns >= self.inactivity_ns:
                state.pending.clear()
        return sessions

    def finalize_all(self, complete: bool = False) -> list[Session]:
        return [
            self._finish(state, complete=complete and not state.acoustically_active)
            for state in self.states.values()
            if state.current
        ]

    def finalize_instance(self, instance_id: str) -> list[Session]:
        """Close sessions from a recorder instance known to have terminated."""
        return [
            self._finish(state, complete=False)
            for state in self.states.values()
            if state.instance_id == instance_id and state.current
        ]

    @staticmethod
    def _apply_message(state: SessionState, event: MidiEvent) -> None:
        if event.status == 0xFF:
            state.pressed.clear()
            state.sustain_channels.clear()
            state.sostenuto_channels.clear()
            return
        if len(event.data) < 1 or event.channel is None:
            return
        channel = event.channel
        if event.is_note_on:
            state.pressed.add((channel, event.data[1]))
        elif event.is_note_off:
            state.pressed.discard((channel, event.data[1]))
        elif event.command == 0xB0 and len(event.data) >= 3:
            controller, value = event.data[1], event.data[2]
            if controller == 64:
                if value >= 64:
                    state.sustain_channels.add(channel)
                else:
                    state.sustain_channels.discard(channel)
            elif controller == 66:
                if value >= 64:
                    state.sostenuto_channels.add(channel)
                else:
                    state.sostenuto_channels.discard(channel)
            elif controller in (120, 123):
                state.pressed = {
                    item for item in state.pressed if item[0] != channel
                }
            elif controller == 121:
                state.sustain_channels.discard(channel)
                state.sostenuto_channels.discard(channel)

    @staticmethod
    def _finish(state: SessionState, complete: bool) -> Session:
        events = tuple(state.current)
        first, last = events[0], events[-1]
        identity = (
            f"{state.instance_id}\0{state.device_id}\0"
            f"{first.sequence}\0{last.sequence}"
        )
        session_id = hashlib.sha256(identity.encode()).hexdigest()[:24]
        session = Session(
            session_id=session_id,
            instance_id=state.instance_id,
            device_id=state.device_id,
            start_sequence=first.sequence,
            end_sequence=last.sequence,
            start_wall_time_ns=first.wall_time_ns,
            end_wall_time_ns=last.wall_time_ns,
            event_count=len(events),
            note_count=state.note_count,
            complete=complete,
            events=events,
        )
        state.current = []
        state.pending = []
        state.pressed.clear()
        state.sustain_channels.clear()
        state.sostenuto_channels.clear()
        state.note_count = 0
        return session


def derive_sessions(
    events: Iterable[MidiEvent], inactivity_seconds: float
) -> list[Session]:
    sessionizer = StreamingSessionizer(inactivity_seconds)
    sessions: list[Session] = []
    for event in events:
        sessions.extend(sessionizer.feed(event))
    sessions.extend(sessionizer.finalize_all(complete=True))
    return sessions
