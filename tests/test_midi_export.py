from __future__ import annotations

import struct
import unittest

from midi_archiver.midi_export import encode_midi, variable_length
from midi_archiver.model import MidiEvent


class MidiExportTests(unittest.TestCase):
    def test_variable_length_encoding(self) -> None:
        self.assertEqual(b"\x00", variable_length(0))
        self.assertEqual(b"\x7f", variable_length(127))
        self.assertEqual(b"\x81\x00", variable_length(128))
        self.assertEqual(b"\xff\x7f", variable_length(16_383))

    def test_standard_midi_contains_channel_events_and_ignores_clock(self) -> None:
        events = (
            MidiEvent(1, 0, 0, "piano", b"\x90\x3c\x64", "run"),
            MidiEvent(2, 10_000_000, 10_000_000, "piano", b"\xf8", "run"),
            MidiEvent(3, 500_000_000, 500_000_000, "piano", b"\x80\x3c\x00", "run"),
        )
        encoded = encode_midi(events)
        self.assertEqual(b"MThd", encoded[:4])
        self.assertEqual((6, 0, 1, 480), struct.unpack(">IHHH", encoded[4:14]))
        self.assertIn(b"\x90\x3c\x64", encoded)
        self.assertIn(b"\x80\x3c\x00", encoded)
        self.assertNotIn(b"\xf8", encoded[14:])
        self.assertTrue(encoded.endswith(b"\x00\xff\x2f\x00"))

    def test_ignored_housekeeping_does_not_add_leading_silence(self) -> None:
        events = (
            MidiEvent(1, 0, 0, "piano", b"\xfe", "run"),
            MidiEvent(2, 86_400_000_000_000, 0, "piano", b"\x90\x3c\x64", "run"),
        )
        encoded = encode_midi(events)
        # Header + track header + fixed tempo event; first note delta is zero.
        self.assertEqual(0, encoded[29])


if __name__ == "__main__":
    unittest.main()
