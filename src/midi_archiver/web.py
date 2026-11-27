from __future__ import annotations

import argparse
import base64
import binascii
import hmac
import json
import logging
import mimetypes
import re
import socket
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .catalog import Catalog
from .config import AppConfig, load_config
from .preview import PreviewRenderer
from .systemd import ready, stopping


LOGGER = logging.getLogger(__name__)
SESSION_PATH = re.compile(r"^/api/sessions/([a-f0-9]{24})(?:/(midi|audio|preview))?$")


class ArchiveServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, address: tuple[str, int], config: AppConfig):
        super().__init__(address, ArchiveRequestHandler)
        self.config = config
        self.catalog_path = config.storage.root / "catalog" / "catalog.sqlite3"
        self.static_root = Path(__file__).with_name("static")
        self.preview_renderer = PreviewRenderer(config)
        self.connection_slots = threading.BoundedSemaphore(
            config.web.maximum_connections
        )
        self.client_counts: dict[str, int] = {}
        self.client_counts_lock = threading.Lock()
        self.auth_password = ""
        if config.web.auth_password_file is not None:
            self.auth_password = config.web.auth_password_file.read_text(
                encoding="utf-8"
            ).strip()
            if not self.auth_password:
                raise RuntimeError("web authentication password file is empty")

    def process_request(self, request: socket.socket, client_address: object) -> None:
        if not self.connection_slots.acquire(blocking=False):
            self._reject_busy(request)
            return
        client_ip = str(client_address[0])
        with self.client_counts_lock:
            count = self.client_counts.get(client_ip, 0)
            if count >= self.config.web.maximum_connections_per_client:
                self.connection_slots.release()
                self._reject_busy(request)
                return
            self.client_counts[client_ip] = count + 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release_slot(client_ip)
            raise

    def _reject_busy(self, request: socket.socket) -> None:
        try:
            request.sendall(
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Connection: close\r\nContent-Length: 0\r\n\r\n"
            )
        finally:
            self.shutdown_request(request)

    def _release_slot(self, client_ip: str) -> None:
        with self.client_counts_lock:
            remaining = self.client_counts.get(client_ip, 1) - 1
            if remaining > 0:
                self.client_counts[client_ip] = remaining
            else:
                self.client_counts.pop(client_ip, None)
        self.connection_slots.release()

    def process_request_thread(self, request: socket.socket, client_address: object) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release_slot(str(client_address[0]))


class ArchiveRequestHandler(BaseHTTPRequestHandler):
    server: ArchiveServer

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(self.server.config.web.request_timeout_seconds)

    def _authenticated(self) -> bool:
        if not self.server.auth_password:
            return True
        authorization = self.headers.get("Authorization", "")
        if authorization.startswith("Basic "):
            try:
                decoded = base64.b64decode(
                    authorization.removeprefix("Basic "), validate=True
                ).decode("utf-8")
                username, password = decoded.split(":", 1)
            except (ValueError, UnicodeDecodeError, binascii.Error):
                pass
            else:
                if hmac.compare_digest(
                    username, self.server.config.web.auth_username
                ) and hmac.compare_digest(password, self.server.auth_password):
                    return True
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("WWW-Authenticate", 'Basic realm="MIDI Archiver"')
        self.send_header("Content-Length", "0")
        self._security_headers()
        self.end_headers()
        return False

    def log_message(self, format_string: str, *args: object) -> None:
        LOGGER.info("%s - %s", self.address_string(), format_string % args)

    def do_OPTIONS(self) -> None:
        if not self._authenticated():
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, HEAD, POST, OPTIONS")
        self._security_headers()
        self.end_headers()

    def do_HEAD(self) -> None:
        if not self._authenticated():
            return
        self._handle(send_body=False)

    def do_GET(self) -> None:
        if not self._authenticated():
            return
        self._handle(send_body=True)

    def do_POST(self) -> None:
        if not self._authenticated():
            return
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin and urlparse(origin).netloc.lower() != host.lower():
            self._json(HTTPStatus.FORBIDDEN, {"error": "cross-origin write denied"})
            return
        parsed = urlparse(self.path)
        match = SESSION_PATH.match(parsed.path)
        if match is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        session_id, action = match.groups()
        if action == "preview":
            with Catalog(self.server.catalog_path) as catalog:
                if catalog.get_session(session_id) is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "session not found"})
                    return
            self._json(
                HTTPStatus.ACCEPTED,
                self.server.preview_renderer.request(session_id),
            )
            return
        if action is not None:
            self._json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method not allowed"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 65_536:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid request body"})
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON"})
            return
        if not isinstance(payload, dict):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "JSON object required"})
            return
        title = payload.get("title")
        notes = payload.get("notes")
        favorite = payload.get("favorite")
        if title is not None and (not isinstance(title, str) or len(title) > 200):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "title is too long"})
            return
        if notes is not None and (not isinstance(notes, str) or len(notes) > 5000):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "notes are too long"})
            return
        if favorite is not None and not isinstance(favorite, bool):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "favorite must be true or false"})
            return
        with Catalog(self.server.catalog_path) as catalog:
            if not catalog.update_annotations(
                session_id, title=title, notes=notes, favorite=favorite
            ):
                self._json(HTTPStatus.NOT_FOUND, {"error": "session not found"})
                return
            self._json(
                HTTPStatus.OK,
                self._public_session(catalog.get_session(session_id) or {}),
            )

    def _handle(self, send_body: bool) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._file(self.server.static_root / "index.html", send_body=send_body)
            return
        if parsed.path.startswith("/static/"):
            name = parsed.path.removeprefix("/static/")
            if not name or "/" in name or "\\" in name or name.startswith("."):
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"}, send_body)
                return
            self._file(self.server.static_root / name, send_body=send_body)
            return
        if parsed.path == "/api/health":
            self._health(send_body)
            return
        if parsed.path == "/api/sessions":
            query = parse_qs(parsed.query)
            try:
                limit = int(query.get("limit", ["100"])[0])
                offset = int(query.get("offset", ["0"])[0])
                if not 1 <= limit <= 500 or not 0 <= offset <= 1_000_000:
                    raise ValueError
            except (ValueError, OverflowError):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid pagination"}, send_body)
                return
            favorite_value = query.get("favorite", [None])[0]
            favorite = None if favorite_value is None else favorite_value == "true"
            with Catalog(self.server.catalog_path) as catalog:
                sessions = catalog.list_sessions(limit, offset, favorite)
            self._json(
                HTTPStatus.OK,
                {"sessions": [self._public_session(item) for item in sessions]},
                send_body,
            )
            return
        match = SESSION_PATH.match(parsed.path)
        if match:
            session_id, action = match.groups()
            self._session(session_id, action, send_body)
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"}, send_body)

    def _health(self, send_body: bool) -> None:
        statuses: dict[str, object] = {}
        status_root = self.server.config.storage.root / "status"
        now = time.time_ns()
        for component in ("recorder", "indexer", "backup", "verify"):
            path = status_root / f"{component}.json"
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                maximum_age_seconds = {
                    "recorder": max(
                        15.0,
                        self.server.config.storage.status_interval_seconds * 3,
                    ),
                    "indexer": 5 * 60,
                    "backup": 30 * 60,
                    "verify": 8 * 24 * 3600,
                }[component]
                age_seconds = max(
                    0.0,
                    (now - int(value.get("updated_wall_time_ns", 0)))
                    / 1_000_000_000,
                )
                value["age_seconds"] = round(age_seconds, 1)
                if age_seconds > maximum_age_seconds:
                    value["reported_state"] = value.get("state", "unknown")
                    value["state"] = "stale"
                statuses[component] = value
            except (OSError, json.JSONDecodeError):
                statuses[component] = {"state": "unknown"}
        self._json(HTTPStatus.OK, statuses, send_body)

    def _session(self, session_id: str, action: str | None, send_body: bool) -> None:
        with Catalog(self.server.catalog_path) as catalog:
            session = catalog.get_session(session_id)
        if session is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": "session not found"}, send_body)
            return
        if action is None:
            self._json(HTTPStatus.OK, self._public_session(session), send_body)
        elif action == "midi":
            self._file(
                Path(session["midi_path"]),
                download_name=f"midi-archiver-{session_id}.mid",
                send_body=send_body,
                confine_to=self.server.config.storage.root / "exports" / "midi",
            )
        elif action == "audio":
            audio = session.get("audio_path")
            if not audio or not Path(audio).is_file():
                self._json(
                    HTTPStatus.ACCEPTED,
                    self.server.preview_renderer.status(session_id),
                    send_body,
                )
            else:
                self._file(
                    Path(audio),
                    send_body=send_body,
                    allow_ranges=True,
                    confine_to=self.server.config.storage.root / "exports" / "audio",
                )
        else:
            self._json(
                HTTPStatus.OK,
                self.server.preview_renderer.status(session_id),
                send_body,
            )

    def _file(
        self,
        path: Path,
        *,
        download_name: str | None = None,
        send_body: bool = True,
        allow_ranges: bool = False,
        confine_to: Path | None = None,
    ) -> None:
        try:
            path = path.resolve(strict=True)
            if confine_to is not None and not path.is_relative_to(
                confine_to.resolve(strict=True)
            ):
                raise OSError("file is outside its archive directory")
            if not path.is_file():
                raise OSError("not a regular file")
            size = path.stat().st_size
        except OSError:
            self._json(HTTPStatus.NOT_FOUND, {"error": "file not found"}, send_body)
            return
        start, end = 0, size - 1
        status = HTTPStatus.OK
        range_header = self.headers.get("Range") if allow_ranges else None
        if range_header and range_header.startswith("bytes="):
            try:
                left, right = range_header.removeprefix("bytes=").split("-", 1)
                if not left:
                    suffix = int(right)
                    if suffix <= 0:
                        raise ValueError
                    start = max(0, size - suffix)
                else:
                    start = int(left)
                    end = int(right) if right else end
                if start < 0 or end < start or end >= size:
                    raise ValueError
                status = HTTPStatus.PARTIAL_CONTENT
            except ValueError:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self._security_headers()
                self.end_headers()
                return
        length = end - start + 1
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, max-age=60")
        if allow_ranges:
            self.send_header("Accept-Ranges", "bytes")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download_name:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{download_name}"'
            )
        self._security_headers()
        self.end_headers()
        if not send_body:
            return
        with path.open("rb") as source:
            source.seek(start)
            remaining = length
            while remaining:
                chunk = source.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _json(
        self, status: HTTPStatus, value: object, send_body: bool = True
    ) -> None:
        body = json.dumps(value, separators=(",", ":"), default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self._security_headers()
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    @staticmethod
    def _public_session(session: dict[str, object]) -> dict[str, object]:
        public = dict(session)
        public.pop("midi_path", None)
        audio_path = session.get("audio_path")
        public["audio_path"] = bool(audio_path and Path(str(audio_path)).is_file())
        public.pop("instance_id", None)
        return public

    def _security_headers(self) -> None:
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; media-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'",
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Serve the local MIDI library")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("/etc/midi-archiver/config.toml"),
    )
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, arguments.log_level.upper()),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = load_config(arguments.config)
    server = ArchiveServer((config.web.bind, config.web.port), config)
    ready(f"Web library listening on {config.web.bind}:{config.web.port}")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stopping("Stopping web library")
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
