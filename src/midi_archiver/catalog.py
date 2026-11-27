from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from .model import Session
from .sessionizer import SessionState
from .atomic import fsync_directory


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=FULL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY,
  instance_id TEXT NOT NULL,
  device_id TEXT NOT NULL,
  start_sequence INTEGER NOT NULL,
  end_sequence INTEGER NOT NULL,
  start_wall_time_ns INTEGER NOT NULL,
  end_wall_time_ns INTEGER NOT NULL,
  event_count INTEGER NOT NULL,
  note_count INTEGER NOT NULL,
  complete INTEGER NOT NULL,
  midi_path TEXT NOT NULL,
  audio_path TEXT,
  title TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  favorite INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS sessions_start_idx
ON sessions(start_wall_time_ns DESC);

CREATE TABLE IF NOT EXISTS processed_journals (
  path TEXT PRIMARY KEY,
  size INTEGER NOT NULL,
  modified_time_ns INTEGER NOT NULL,
  processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS session_states (
  instance_id TEXT NOT NULL,
  device_id TEXT NOT NULL,
  state_json TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(instance_id, device_id)
);
"""


class Catalog:
    def __init__(self, path: Path, readonly: bool = False):
        if not readonly:
            path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.storage_root = path.resolve().parent.parent
        if readonly:
            self.connection = sqlite3.connect(
                f"file:{path.resolve().as_posix()}?mode=ro", uri=True, timeout=30
            )
        else:
            self.connection = sqlite3.connect(path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        if not readonly:
            self.connection.executescript(SCHEMA)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "Catalog":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def processed_paths(self) -> set[str]:
        return {
            row["path"]
            for row in self.connection.execute("SELECT path FROM processed_journals")
        }

    def load_states(self) -> list[SessionState]:
        return [
            SessionState.from_json(row["state_json"])
            for row in self.connection.execute(
                "SELECT state_json FROM session_states"
            )
        ]

    def save_state(self, state: SessionState) -> None:
        self.connection.execute(
            """
            INSERT INTO session_states(instance_id, device_id, state_json)
            VALUES (?, ?, ?)
            ON CONFLICT(instance_id, device_id) DO UPDATE SET
              state_json=excluded.state_json,
              updated_at=CURRENT_TIMESTAMP
            """,
            (state.instance_id, state.device_id, state.to_json()),
        )

    def mark_processed(self, path: Path) -> None:
        stat = path.stat()
        self.connection.execute(
            """
            INSERT INTO processed_journals(path, size, modified_time_ns)
            VALUES (?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
              size=excluded.size,
              modified_time_ns=excluded.modified_time_ns,
              processed_at=CURRENT_TIMESTAMP
            """,
            (str(path.resolve()), stat.st_size, stat.st_mtime_ns),
        )

    def reset_index_state(self) -> None:
        """Force journals to be replayed while retaining user annotations."""
        self.connection.execute("DELETE FROM processed_journals")
        self.connection.execute("DELETE FROM session_states")

    def prune_sessions(self, keep_ids: set[str]) -> list[Path]:
        stale_files: list[Path] = []
        rows = self.connection.execute(
            "SELECT session_id, midi_path, audio_path FROM sessions"
        ).fetchall()
        for row in rows:
            if row["session_id"] in keep_ids:
                continue
            expanded = self._expanded_row(dict(row))
            for column in ("midi_path", "audio_path"):
                if expanded.get(column):
                    stale_files.append(Path(expanded[column]))
            self.connection.execute(
                "DELETE FROM sessions WHERE session_id = ?", (row["session_id"],)
            )
        return stale_files

    def upsert_session(self, session: Session, midi_path: Path) -> None:
        self.connection.execute(
            """
            INSERT INTO sessions(
              session_id, instance_id, device_id, start_sequence,
              end_sequence, start_wall_time_ns, end_wall_time_ns,
              event_count, note_count, complete, midi_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
              end_sequence=excluded.end_sequence,
              start_wall_time_ns=excluded.start_wall_time_ns,
              end_wall_time_ns=excluded.end_wall_time_ns,
              event_count=excluded.event_count,
              note_count=excluded.note_count,
              complete=excluded.complete,
              midi_path=excluded.midi_path,
              updated_at=CURRENT_TIMESTAMP
            """,
            (
                session.session_id,
                session.instance_id,
                session.device_id,
                session.start_sequence,
                session.end_sequence,
                session.start_wall_time_ns,
                session.end_wall_time_ns,
                session.event_count,
                session.note_count,
                int(session.complete),
                self._stored_path(midi_path),
            ),
        )

    def list_sessions(
        self, limit: int = 100, offset: int = 0, favorite: bool | None = None
    ) -> list[dict[str, Any]]:
        where = ""
        parameters: list[object] = []
        if favorite is not None:
            where = "WHERE favorite = ?"
            parameters.append(int(favorite))
        parameters.extend([min(max(limit, 1), 500), max(offset, 0)])
        rows = self.connection.execute(
            f"""
            SELECT * FROM sessions
            {where}
            ORDER BY start_wall_time_ns DESC
            LIMIT ? OFFSET ?
            """,
            parameters,
        )
        return [self._expanded_row(dict(row)) for row in rows]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return self._expanded_row(dict(row)) if row is not None else None

    def update_annotations(
        self,
        session_id: str,
        *,
        title: str | None = None,
        notes: str | None = None,
        favorite: bool | None = None,
    ) -> bool:
        assignments: list[str] = []
        values: list[object] = []
        for column, value in (
            ("title", title),
            ("notes", notes),
            ("favorite", None if favorite is None else int(favorite)),
        ):
            if value is not None:
                assignments.append(f"{column} = ?")
                values.append(value)
        if not assignments:
            return self.get_session(session_id) is not None
        assignments.append("updated_at = CURRENT_TIMESTAMP")
        values.append(session_id)
        cursor = self.connection.execute(
            f"UPDATE sessions SET {', '.join(assignments)} WHERE session_id = ?",
            values,
        )
        self.connection.commit()
        return cursor.rowcount == 1

    def set_audio_path(self, session_id: str, path: Path) -> None:
        self.connection.execute(
            "UPDATE sessions SET audio_path = ?, updated_at=CURRENT_TIMESTAMP WHERE session_id = ?",
            (self._stored_path(path), session_id),
        )
        self.connection.commit()

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()

    def snapshot(self, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.tmp")
        temporary.unlink(missing_ok=True)
        target = sqlite3.connect(temporary)
        try:
            self.connection.backup(target)
            target.commit()
            target.close()
            with temporary.open("rb") as source:
                os.fsync(source.fileno())
            os.replace(temporary, destination)
            fsync_directory(destination.parent)
        finally:
            try:
                target.close()
            except sqlite3.Error:
                pass
            temporary.unlink(missing_ok=True)

    def integrity_check(self) -> str:
        row = self.connection.execute("PRAGMA integrity_check").fetchone()
        return str(row[0])

    def _stored_path(self, path: Path) -> str:
        resolved = path.resolve()
        try:
            return resolved.relative_to(self.storage_root).as_posix()
        except ValueError:
            return str(resolved)

    def _expanded_row(self, row: dict[str, Any]) -> dict[str, Any]:
        for column in ("midi_path", "audio_path"):
            value = row.get(column)
            if value and not Path(str(value)).is_absolute():
                row[column] = str((self.storage_root / str(value)).resolve())
        return row
