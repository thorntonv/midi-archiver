from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from midi_archiver.journal import (
    SegmentWriter,
    read_segment,
    repair_missing_checksums,
    recover_open_segment,
    recover_open_segments,
    sealed_segments,
    validate_segment,
    write_all,
)
from midi_archiver.model import MidiEvent


class JournalTests(unittest.TestCase):
    def event(self, sequence: int) -> MidiEvent:
        return MidiEvent(
            sequence=sequence,
            monotonic_ns=1_000_000_000 + sequence,
            wall_time_ns=2_000_000_000 + sequence,
            device_id="test-piano",
            data=bytes([0x90, 60 + sequence, 100]),
            instance_id="instance",
        )

    def test_round_trip_and_checksum(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            writer = SegmentWriter(Path(directory), "instance", "boot")
            writer.append(self.event(1))
            writer.append(self.event(2))
            path = writer.seal()
            header, count = validate_segment(path)
            self.assertEqual("instance", header.instance_id)
            self.assertEqual(2, count)
            self.assertTrue(path.with_suffix(".mjr.sha256").exists())
            self.assertEqual([1, 2], [event.sequence for event in read_segment(path)])

    def test_device_lifecycle_marker_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            writer = SegmentWriter(Path(directory), "instance", "boot")
            marker = MidiEvent(
                sequence=1,
                monotonic_ns=1,
                wall_time_ns=2,
                device_id="test-piano",
                data=b"",
                instance_id="instance",
                kind="device_disconnected",
            )
            writer.append(marker)
            recovered = list(read_segment(writer.seal()))
            self.assertEqual("device_disconnected", recovered[0].kind)
            self.assertEqual(b"", recovered[0].data)

    def test_recovery_truncates_partial_tail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            writer = SegmentWriter(Path(directory), "instance", "boot")
            writer.append(self.event(1))
            writer.sync()
            open_path = writer.open_path
            writer.output.close()
            with open_path.open("ab") as output:
                output.write(b"\x00\x00\x00\x20partial")
            recovered = recover_open_segment(open_path)
            self.assertEqual([1], [event.sequence for event in read_segment(recovered)])
            self.assertTrue(recovered.name.endswith(".recovered"))

    def test_corrupt_open_header_is_quarantined_without_blocking_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            damaged = root / "damaged.mjr.open"
            damaged.write_bytes(b"bad")
            self.assertEqual([], recover_open_segments(root))
            self.assertFalse(damaged.exists())
            quarantined = list(root.glob("damaged.mjr.corrupt-*"))
            self.assertEqual(1, len(quarantined))
            self.assertEqual(b"bad", quarantined[0].read_bytes())
            self.assertEqual([], sealed_segments(root))

    def test_empty_segment_does_not_rotate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            writer = SegmentWriter(Path(directory), "instance", "boot")
            self.assertFalse(writer.should_rotate(0, 1))
            writer.close()

    def test_write_all_handles_short_writes_and_rejects_no_progress(self) -> None:
        class ShortOutput:
            def __init__(self, stop: bool = False):
                self.value = bytearray()
                self.stop = stop

            def write(self, data):
                if self.stop:
                    return 0
                count = min(2, len(data))
                self.value.extend(data[:count])
                return count

        output = ShortOutput()
        write_all(output, b"abcdef")
        self.assertEqual(b"abcdef", bytes(output.value))
        with self.assertRaises(OSError):
            write_all(ShortOutput(stop=True), b"x")

    def test_missing_checksum_is_repaired_after_validating_segment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            writer = SegmentWriter(root, "instance", "boot")
            writer.append(self.event(1))
            segment = writer.seal()
            segment.with_suffix(".mjr.sha256").unlink()
            self.assertEqual([segment], repair_missing_checksums(root))
            self.assertTrue(segment.with_suffix(".mjr.sha256").is_file())


if __name__ == "__main__":
    unittest.main()
