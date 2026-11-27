from __future__ import annotations

import base64
import http.client
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path

from midi_archiver.catalog import Catalog
from midi_archiver.config import AppConfig, StorageConfig, WebConfig
from midi_archiver.model import MidiEvent, Session
from midi_archiver.web import ArchiveServer


class WebTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        password_file = self.root / "password"
        password_file.write_text("secret\n", encoding="utf-8")
        config = replace(
            AppConfig(),
            storage=StorageConfig(root=self.root, minimum_free_bytes=0, reserve_bytes=0),
            web=WebConfig(
                bind="127.0.0.1",
                port=0,
                auth_username="midi",
                auth_password_file=password_file,
            ),
        )
        self.server = ArchiveServer(("127.0.0.1", 0), config)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        encoded = base64.b64encode(b"midi:secret").decode("ascii")
        self.authorization = {"Authorization": f"Basic {encoded}"}

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temporary.cleanup()

    def request(
        self,
        method: str,
        path: str,
        body: str | None = None,
        authenticated: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = dict(self.authorization) if authenticated else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        result = response.status, response.read()
        connection.close()
        return result

    def test_authentication_and_malformed_json_object(self) -> None:
        self.assertEqual(401, self.request("GET", "/api/health", authenticated=False)[0])
        self.assertEqual(
            400,
            self.request(
                "POST", "/api/sessions/aaaaaaaaaaaaaaaaaaaaaaaa", body="[]"
            )[0],
        )
        self.assertEqual(
            403,
            self.request(
                "POST",
                "/api/sessions/aaaaaaaaaaaaaaaaaaaaaaaa/preview",
                extra_headers={"Origin": "https://attacker.example"},
            )[0],
        )
        self.assertEqual(
            400,
            self.request("GET", "/api/sessions?offset=999999999999999999999")[0],
        )

    def test_catalog_path_outside_exports_is_not_served(self) -> None:
        outside = self.root / "private.txt"
        outside.write_text("not MIDI", encoding="utf-8")
        event = MidiEvent(1, 1, 1, "piano", b"\x90\x3c\x64", "run")
        session = Session(
            session_id="a" * 24,
            instance_id="run",
            device_id="piano",
            start_sequence=1,
            end_sequence=1,
            start_wall_time_ns=1,
            end_wall_time_ns=1,
            event_count=1,
            note_count=1,
            complete=True,
            events=(event,),
        )
        with Catalog(self.root / "catalog" / "catalog.sqlite3") as catalog:
            catalog.upsert_session(session, outside)
            catalog.commit()
        self.assertEqual(
            404, self.request("GET", f"/api/sessions/{session.session_id}/midi")[0]
        )


if __name__ == "__main__":
    unittest.main()
