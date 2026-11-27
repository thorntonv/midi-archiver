from __future__ import annotations

import unittest

from midi_archiver.model import MidiEvent
from midi_archiver.sessionizer import StreamingSessionizer, derive_sessions


SECOND = 1_000_000_000


def event(sequence: int, second: int, data: bytes) -> MidiEvent:
    return MidiEvent(
        sequence=sequence,
        monotonic_ns=second * SECOND,
        wall_time_ns=(1_700_000_000 + second) * SECOND,
        device_id="piano",
        data=data,
        instance_id="run",
    )


def lifecycle(sequence: int, second: int, kind: str) -> MidiEvent:
    return MidiEvent(
        sequence=sequence,
        monotonic_ns=second * SECOND,
        wall_time_ns=(1_700_000_000 + second) * SECOND,
        device_id="piano",
        data=b"",
        instance_id="run",
        kind=kind,
    )


class SessionizerTests(unittest.TestCase):
    def test_velocity_zero_note_on_releases_key(self) -> None:
        events = [
            event(1, 0, b"\x90\x3c\x64"),
            event(2, 1, b"\x90\x3c\x00"),
            event(3, 122, b"\x90\x40\x64"),
            event(4, 123, b"\x80\x40\x00"),
        ]
        sessions = derive_sessions(events, 120)
        self.assertEqual(2, len(sessions))
        self.assertEqual(1, sessions[0].note_count)
        self.assertTrue(sessions[0].complete)

    def test_sustain_prevents_false_boundary(self) -> None:
        sessionizer = StreamingSessionizer(120)
        stream = [
            event(1, 0, b"\x90\x3c\x64"),
            event(2, 1, b"\xb0\x40\x7f"),
            event(3, 2, b"\x80\x3c\x00"),
            event(4, 130, b"\x90\x40\x64"),
            event(5, 131, b"\x80\x40\x00"),
            event(6, 132, b"\xb0\x40\x00"),
            event(7, 253, b"\x90\x43\x64"),
        ]
        completed = []
        for item in stream:
            completed.extend(sessionizer.feed(item))
        self.assertEqual(1, len(completed))
        self.assertEqual(2, completed[0].note_count)
        self.assertEqual(6, completed[0].event_count)

    def test_large_gap_forces_incomplete_recovery_boundary(self) -> None:
        sessionizer = StreamingSessionizer(120, maximum_active_gap_seconds=3600)
        self.assertEqual([], sessionizer.feed(event(1, 0, b"\x90\x3c\x64")))
        completed = sessionizer.feed(event(2, 3601, b"\x90\x40\x64"))
        self.assertEqual(1, len(completed))
        self.assertFalse(completed[0].complete)

    def test_disconnect_closes_active_session_as_incomplete(self) -> None:
        sessionizer = StreamingSessionizer(120)
        self.assertEqual([], sessionizer.feed(event(1, 0, b"\x90\x3c\x64")))
        completed = sessionizer.feed(lifecycle(2, 2, "device_disconnected"))
        self.assertEqual(1, len(completed))
        self.assertFalse(completed[0].complete)
        self.assertEqual(2, completed[0].event_count)

    def test_realtime_housekeeping_does_not_extend_or_enter_session(self) -> None:
        sessionizer = StreamingSessionizer(10)
        self.assertEqual([], sessionizer.feed(event(1, 0, b"\xfe")))
        self.assertEqual([], sessionizer.feed(event(2, 1, b"\xf1\x00")))
        self.assertEqual({}, sessionizer.states)
        sessionizer.feed(event(3, 2, b"\x90\x3c\x64"))
        sessionizer.feed(event(4, 3, b"\x80\x3c\x00"))
        self.assertEqual([], sessionizer.feed(event(5, 100, b"\xf8")))
        sessions = sessionizer.finalize_idle((1_700_000_100) * SECOND)
        self.assertEqual(1, len(sessions))
        self.assertEqual(2, sessions[0].event_count)

    def test_system_reset_releases_held_state(self) -> None:
        sessionizer = StreamingSessionizer(10)
        sessionizer.feed(event(1, 0, b"\x90\x3c\x64"))
        sessionizer.feed(event(2, 1, b"\xff"))
        sessions = sessionizer.finalize_idle((1_700_000_012) * SECOND)
        self.assertEqual(1, len(sessions))
        self.assertTrue(sessions[0].complete)

    def test_stale_held_note_is_recovered_as_incomplete(self) -> None:
        sessionizer = StreamingSessionizer(10, maximum_active_gap_seconds=60)
        sessionizer.feed(event(1, 0, b"\x90\x3c\x64"))
        sessions = sessionizer.finalize_idle((1_700_000_061) * SECOND)
        self.assertEqual(1, len(sessions))
        self.assertFalse(sessions[0].complete)

    def test_terminated_instance_closes_held_note_immediately(self) -> None:
        sessionizer = StreamingSessionizer(120)
        sessionizer.feed(event(1, 0, b"\x90\x3c\x64"))
        sessions = sessionizer.finalize_instance("run")
        self.assertEqual(1, len(sessions))
        self.assertFalse(sessions[0].complete)


if __name__ == "__main__":
    unittest.main()
