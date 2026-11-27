from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from midi_archiver.catalog import Catalog
from midi_archiver.indexer import index
from midi_archiver.journal import SegmentWriter, recover_open_segments
from midi_archiver.model import MidiEvent


class IndexerTests(unittest.TestCase):
    def test_incremental_index_preserves_completed_session(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.toml"
            config.write_text(
                f'[storage]\nroot = "{root.as_posix()}"\n\n'
                '[sessions]\ninactivity_seconds = 1\n',
                encoding="utf-8",
            )
            journal_root = root / "journal"
            journal_root.mkdir()
            (journal_root / "poisoned.mjr.open").write_bytes(b"bad")
            recover_open_segments(journal_root)
            writer = SegmentWriter(journal_root, "run", "boot")
            old = time.time_ns() - 10_000_000_000
            writer.append(MidiEvent(1, 1, old, "piano", b"\x90\x3c\x64", "run"))
            writer.append(MidiEvent(2, 2, old + 1, "piano", b"\x80\x3c\x00", "run"))
            writer.seal()

            self.assertEqual((1, 1), index(config))
            self.assertEqual((0, 0), index(config))
            with Catalog(root / "catalog" / "catalog.sqlite3") as catalog:
                sessions = catalog.list_sessions()
                self.assertEqual(1, len(sessions))
                self.assertTrue(Path(sessions[0]["midi_path"]).is_file())
                stored = catalog.connection.execute(
                    "SELECT midi_path FROM sessions"
                ).fetchone()[0]
                self.assertFalse(Path(stored).is_absolute())
                catalog.update_annotations(sessions[0]["session_id"], title="Keep me")
                catalog.connection.execute(
                    """
                    INSERT INTO sessions(
                      session_id, instance_id, device_id, start_sequence,
                      end_sequence, start_wall_time_ns, end_wall_time_ns,
                      event_count, note_count, complete, midi_path, title
                    )
                    SELECT ?, instance_id, device_id, start_sequence,
                      end_sequence, start_wall_time_ns, end_wall_time_ns,
                      event_count, note_count, complete, midi_path, ?
                    FROM sessions LIMIT 1
                    """,
                    ("f" * 24, "Obsolete"),
                )
                catalog.commit()
                self.assertEqual("ok", catalog.integrity_check())
            self.assertEqual((1, 1), index(config, rebuild=True))
            with Catalog(root / "catalog" / "catalog.sqlite3") as catalog:
                rebuilt = catalog.list_sessions()
                self.assertEqual(1, len(rebuilt))
                self.assertEqual("Keep me", rebuilt[0]["title"])


if __name__ == "__main__":
    unittest.main()
