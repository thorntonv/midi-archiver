from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from midi_archiver.indexer import index
from midi_archiver.journal import SegmentWriter
from midi_archiver.model import MidiEvent


ROOT = Path(__file__).parents[1] / ".dev-data"


def main() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    base_wall = time.time_ns() - 3_600_000_000_000
    writer = SegmentWriter(ROOT / "journal", "demo-run", "demo-boot")
    sequence = 1
    for session_offset, notes in ((0, (60, 64, 67, 72)), (600, (57, 60, 64, 69, 72))):
        for position, note in enumerate(notes):
            second = session_offset + position * 2
            writer.append(
                MidiEvent(
                    sequence,
                    second * 1_000_000_000,
                    base_wall + second * 1_000_000_000,
                    "demo-piano",
                    bytes([0x90, note, 88 + position]),
                    "demo-run",
                )
            )
            sequence += 1
            writer.append(
                MidiEvent(
                    sequence,
                    (second + 1) * 1_000_000_000,
                    base_wall + (second + 1) * 1_000_000_000,
                    "demo-piano",
                    bytes([0x80, note, 0]),
                    "demo-run",
                )
            )
            sequence += 1
    writer.seal()
    index(Path(__file__).parents[1] / "config.dev.toml")


if __name__ == "__main__":
    main()
