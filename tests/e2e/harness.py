"""Local end-to-end test harness for tg-atoll-bridge.

Runs the real CLI as subprocesses against:
- a local mock Atoll HTTP server (configurable via ATOLL_BASE_URL),
- a TLS MITM proxy that terminates https://api.telegram.org and https://t.me,
- a temporary SQLite state directory / Telegram Desktop export.

No real network access is required.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

REPO = Path(__file__).resolve().parents[2]
PYTHON = sys.executable


def wait_until(
    predicate: Callable[[], bool],
    *,
    timeout: float = 8.0,
    interval: float = 0.02,
    message: str = "condition not met",
) -> None:
    deadline = time.monotonic() + timeout
    last_exc: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception as exc:  # pragma: no cover - diagnostic aid
            last_exc = exc
        time.sleep(interval)
    suffix = f" (last error: {last_exc!r})" if last_exc else ""
    raise AssertionError(f"Timed out after {timeout}s waiting for: {message}{suffix}")


def _parse_multipart(content_type: str, body: bytes) -> list[dict[str, Any]]:
    if "boundary=" not in content_type:
        return []
    boundary = content_type.split("boundary=", 1)[1].strip().strip('"')
    sep = b"--" + boundary.encode()
    parts: list[dict[str, Any]] = []
    for chunk in body.split(sep)[1:]:
        if chunk.startswith(b"--"):
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        if b"\r\n\r\n" not in chunk:
            continue
        head, data = chunk.split(b"\r\n\r\n", 1)
        if data.endswith(b"\r\n"):
            data = data[:-2]
        head_text = head.decode("latin1")
        name = ""
        filename = None
        part_ct = ""
        for line in head_text.split("\r\n"):
            low = line.lower()
            if low.startswith("content-disposition:"):
                for token in line.split(";"):
                    token = token.strip()
                    if token.startswith("name="):
                        name = token.split("=", 1)[1].strip('"')
                    elif token.startswith("filename="):
                        filename = token.split("=", 1)[1].strip('"')
            elif low.startswith("content-type:"):
                part_ct = line.split(":", 1)[1].strip()
        parts.append(
            {
                "name": name,
                "filename": filename,
                "content_type": part_ct,
                "data": data,
            }
        )
    return parts


def _sniff(content: bytes) -> str | None:
    if len(content) >= 12 and content[4:8] == b"ftyp":
        return "video/mp4"
    if content.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if content.startswith(b"OggS"):
        return "application/ogg"
    if content.startswith(b"ID3") or (
        len(content) >= 2 and content[0] == 0xFF and (content[1] & 0xE0) == 0xE0
    ):
        return "audio/mpeg"
    if content.startswith(b"RIFF") and content[8:12] == b"WAVE":
        return "audio/wav"
    if content.startswith(b"GIF87a") or content.startswith(b"GIF89a"):
        return "image/gif"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    return None


class MockAtollState:
    """State and routing for the mock Atoll REST API."""

    def __init__(self, token: str = "secret-token") -> None:
        self.token = token
        self.lock = threading.RLock()
        self.profile = {"domain": "mock.atoll.test", "name": "Mock Atoll", "owner": "owner"}
        self.posts: list[dict[str, Any]] = []
        self.uploads: list[dict[str, Any]] = []
        self.create_attempts: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.notifications: list[dict[str, Any]] = []
        self.notification_polls = 0
        self.profile_gets = 0
        self.create_responses: deque[tuple[int, str]] = deque()
        self.update_responses: deque[tuple[int, str]] = deque()
        self.post_list_page_size: int | None = None
        self.max_retries_hint = None

    def reset_requests(self) -> None:
        with self.lock:
            self.requests.clear()

    def fail_next_create(self, status: int, count: int = 1, text: str = "injected failure") -> None:
        with self.lock:
            for _ in range(count):
                self.create_responses.append((status, text))

    def fail_next_update(self, status: int, count: int = 1, text: str = "injected failure") -> None:
        with self.lock:
            for _ in range(count):
                self.update_responses.append((status, text))

    def add_existing_post(self, url: str, published_at: str, content: str) -> None:
        with self.lock:
            self.posts.append({"url": url, "published_at": published_at, "content": content})

    def reset_posts(self) -> None:
        with self.lock:
            self.posts.clear()

    def handle(
        self, method: str, path: str, headers: dict[str, str], raw: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        with self.lock:
            self.requests.append({"method": method, "path": path, "headers": headers})
        auth = headers.get("authorization", "")
        if auth != f"Bearer {self.token}":
            return 401, {"Content-Type": "application/json"}, b'{"error":"unauthorized"}'

        if method == "POST" and path == "/api/profile_get":
            with self.lock:
                self.profile_gets += 1
                profile = dict(self.profile)
            return 200, {"Content-Type": "application/json"}, json.dumps(profile).encode()

        if method == "POST" and path == "/api/upload":
            parts = _parse_multipart(headers.get("content-type", ""), raw)
            file_part = next((p for p in parts if p["name"] == "file"), None)
            if file_part is None:
                return 400, {"Content-Type": "application/json"}, b'{"error":"no file"}'
            alt = next((p["data"].decode() for p in parts if p["name"] == "alt"), "")
            data = file_part["data"]
            sniffed = _sniff(data)
            if sniffed == "application/ogg" or sniffed is None:
                return (
                    400,
                    {"Content-Type": "application/json"},
                    json.dumps({"error": f"unsupported media: {sniffed}"}).encode(),
                )
            with self.lock:
                upload_id = f"media_{len(self.uploads) + 1}"
                record = {
                    "id": upload_id,
                    "filename": file_part["filename"],
                    "content_type": file_part["content_type"],
                    "alt": alt,
                    "data": data,
                    "sniffed": sniffed,
                }
                self.uploads.append(record)
            return 200, {"Content-Type": "application/json"}, json.dumps({"id": upload_id}).encode()

        if method == "POST" and path == "/api/post_create":
            body = json.loads(raw or b"{}")
            with self.lock:
                self.create_attempts.append({"body": body, "ok": False})
                if self.create_responses:
                    status, text = self.create_responses.popleft()
                    self.create_attempts[-1]["status"] = status
                    return status, {"Content-Type": "text/plain"}, text.encode()
                n = len(self.posts) + 1
                url = f"https://mock.atoll.test/p/{n}"
                post = {
                    "url": url,
                    "published_at": body.get("published_at", ""),
                    "content": body.get("content", ""),
                    "media": body.get("media", []),
                    "refs": body.get("refs", []),
                    "audience": body.get("audience"),
                    "raw": body,
                }
                self.posts.append(post)
                self.create_attempts[-1]["ok"] = True
                self.create_attempts[-1]["status"] = 200
                self.create_attempts[-1]["post"] = post
            return 200, {"Content-Type": "application/json"}, json.dumps({"url": url}).encode()

        if method == "POST" and path == "/api/post_update":
            body = json.loads(raw or b"{}")
            with self.lock:
                self.updates.append(body)
                if self.update_responses:
                    status, text = self.update_responses.popleft()
                    return status, {"Content-Type": "text/plain"}, text.encode()
                for post in self.posts:
                    if post["url"] == body.get("url"):
                        if "content" in body:
                            post["content"] = body["content"]
                        if "media" in body:
                            post["media"] = body["media"]
                        if "quotes" in body:
                            post["quotes"] = body["quotes"]
                        post.setdefault("update_bodies", []).append(body)
                        break
            return 200, {"Content-Type": "application/json"}, json.dumps({"url": body.get("url")}).encode()

        if method == "POST" and path == "/api/post_list":
            body = json.loads(raw or b"{}")
            with self.lock:
                start = 0
                before = str(body.get("before") or "")
                if before:
                    try:
                        start = int(before)
                    except ValueError:
                        start = 0
                page_size = self.post_list_page_size or max(1, len(self.posts))
                page = self.posts[start : start + page_size]
                nxt = "" if start + page_size >= len(self.posts) else str(start + page_size)
                payload = {
                    "posts": [
                        {
                            "url": p["url"],
                            "published_at": p.get("published_at", ""),
                            "content": p.get("content", ""),
                        }
                        for p in page
                    ],
                    "next": nxt,
                }
            return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()

        if method == "POST" and path == "/api/notifications_list":
            with self.lock:
                self.notification_polls += 1
                payload = {"notifications": list(self.notifications), "next": ""}
            return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()

        return 404, {"Content-Type": "application/json"}, b'{"error":"not found"}'


class MockHttpServer:
    def __init__(self, state: MockAtollState) -> None:
        self.state = state
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:
                return

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length else b""
                headers = {k.lower(): v for k, v in self.headers.items()}
                status, resp_headers, body = outer.state.handle(self.command, self.path, headers, raw)
                self.send_response(status)
                for key, value in resp_headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = _handle
            do_GET = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class MockTelegramState:
    """Bot API mock with Telegram-like update acknowledgement semantics."""

    def __init__(self, bot_token: str = "123456:TEST_TOKEN") -> None:
        self.bot_token = bot_token
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self.updates: dict[int, dict[str, Any]] = {}
        self.get_updates_calls: list[int | None] = []
        self.get_updates_batches: list[list[int]] = []
        self.methods: list[str] = []
        self.get_file_calls: list[str] = []
        self.downloads: list[str] = []
        self.sent_messages: list[dict[str, Any]] = []
        self.files: dict[str, dict[str, Any]] = {}
        self.files_by_path: dict[str, bytes] = {}
        self.next_message_id = 5000
        self.bot_username = "mock_bot"
        self.bot_id = 999000
        self._last_returned_key: tuple[int, ...] | None = None
        self.replied_messages: dict[int, dict[str, Any]] = {}

    def add_file(
        self,
        file_id: str,
        file_path: str,
        data: bytes,
        *,
        error: str | None = None,
    ) -> None:
        with self.lock:
            entry: dict[str, Any] = {"file_path": file_path, "data": data}
            if error is not None:
                entry["error"] = error
            self.files[file_id] = entry
            if error is None:
                self.files_by_path[file_path] = data

    def push_update(self, update: dict[str, Any]) -> None:
        with self.condition:
            self.updates[int(update["update_id"])] = update
            self.condition.notify_all()

    def _method_payload(self) -> tuple[int, bytes]:
        return 200, json.dumps({"ok": True, "result": True}).encode()

    def handle(
        self, method: str, path: str, headers: dict[str, str], raw: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        parsed = urlparse(path)
        if method == "GET" and parsed.path.startswith("/file/bot"):
            rest = parsed.path[len("/file/bot") :]
            token, _, file_path = rest.partition("/")
            if token != self.bot_token:
                return 401, {"Content-Type": "text/plain"}, b"Unauthorized"
            with self.lock:
                self.downloads.append(file_path)
                data = self.files_by_path.get(file_path)
            if data is None:
                return 404, {"Content-Type": "text/plain"}, b"Not Found"
            ctype = _sniff(data) or "application/octet-stream"
            return 200, {"Content-Type": ctype}, data

        if method == "POST" and parsed.path.startswith("/bot"):
            rest = parsed.path[len("/bot") :]
            token, _, method_name = rest.partition("/")
            with self.lock:
                self.methods.append(method_name)
            if token != self.bot_token:
                return 200, {"Content-Type": "application/json"}, json.dumps(
                    {"ok": False, "error_code": 401, "description": "Unauthorized"}
                ).encode()
            body = json.loads(raw or b"{}") if raw else {}
            if method_name == "getMe":
                result: Any = {
                    "id": self.bot_id,
                    "is_bot": True,
                    "first_name": "Mock",
                    "username": self.bot_username,
                }
            elif method_name == "getUpdates":
                result = self._get_updates(body)
            elif method_name == "getFile":
                result = self._get_file(body)
            elif method_name == "sendMessage":
                result = self._send_message(body)
            else:
                return 200, {"Content-Type": "application/json"}, json.dumps(
                    {"ok": False, "error_code": 404, "description": f"unknown method {method_name}"}
                ).encode()
            return 200, {"Content-Type": "application/json"}, json.dumps({"ok": True, "result": result}).encode()

        return 404, {"Content-Type": "text/plain"}, b"Not Found"

    def _get_updates(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        raw_offset = body.get("offset")
        offset = int(raw_offset) if raw_offset is not None else None
        with self.condition:
            self.get_updates_calls.append(offset)
            if offset is not None:
                for uid in [u for u in self.updates if u < offset]:
                    self.updates.pop(uid, None)
            waiting = [u for u in self.updates if offset is None or u >= offset]
            if not waiting:
                timeout = min(float(body.get("timeout") or 0), 0.25)
                if timeout > 0:
                    self.condition.wait(timeout=timeout)
                waiting = sorted(u for u in self.updates if offset is None or u >= offset)
            else:
                waiting.sort()
                key = tuple(waiting)
                if key == self._last_returned_key:
                    # Slow down repeated redelivery to avoid a CPU-burning tight loop while
                    # still faithfully reproducing Bot API semantics.
                    time.sleep(0.05)
                self._last_returned_key = key
            batch = [self.updates[u] for u in waiting][:100]
            self.get_updates_batches.append([int(u["update_id"]) for u in batch])
            return batch

    def _get_file(self, body: dict[str, Any]) -> Any:
        file_id = str(body.get("file_id") or "")
        with self.lock:
            self.get_file_calls.append(file_id)
            entry = self.files.get(file_id)
        if entry is None:
            raise _TelegramApiError(400, "Bad Request: invalid file_id")
        if entry.get("error"):
            raise _TelegramApiError(400, str(entry["error"]))
        return {"file_id": file_id, "file_path": entry["file_path"], "file_size": len(entry["data"])}

    def _send_message(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            message_id = self.next_message_id
            self.next_message_id += 1
            reply = body.get("reply_parameters") or {}
            record = {
                "message_id": message_id,
                "chat_id": body.get("chat_id"),
                "text": body.get("text", ""),
                "reply_to_message_id": reply.get("message_id") if isinstance(reply, dict) else None,
                "link_preview": body.get("link_preview_options"),
            }
            self.sent_messages.append(record)
            result = {
                "message_id": message_id,
                "date": 1700000000,
                "chat": {"id": body.get("chat_id"), "type": "private"},
                "text": body.get("text", ""),
            }
            return result


class _TelegramApiError(Exception):
    def __init__(self, code: int, description: str) -> None:
        self.code = code
        self.description = description
        super().__init__(description)


# Make Telegram API error formatting match Bot API JSON responses.
def _tg_wrap_handle(state: MockTelegramState) -> Callable[..., tuple[int, dict[str, str], bytes]]:
    orig = state.handle

    def wrapped(method: str, path: str, headers: dict[str, str], raw: bytes) -> tuple[int, dict[str, str], bytes]:
        try:
            return orig(method, path, headers, raw)
        except _TelegramApiError as exc:
            payload = {"ok": False, "error_code": exc.code, "description": exc.description}
            return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()

    return wrapped


class MockWebState:
    """Mock https://t.me/s/<channel> and https://t.me/file/*."""

    def __init__(self, channel: str = "mock_channel") -> None:
        self.channel = channel
        self.lock = threading.RLock()
        self.pages: dict[str, str] = {}
        self.files: dict[str, tuple[str, bytes]] = {}
        self.requests: list[str] = []

    def set_page(self, html: str, *, before: str = "") -> None:
        with self.lock:
            self.pages[before] = html

    def add_file(self, name: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        with self.lock:
            self.files[name] = (content_type, data)
        return f"https://t.me/file/{name}"

    def handle(
        self, method: str, path: str, headers: dict[str, str], raw: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        parsed = urlparse(path)
        with self.lock:
            self.requests.append(path)
        if method == "GET" and parsed.path == f"/s/{self.channel}":
            qs = parse_qs(parsed.query)
            before = qs.get("before", [""])[0]
            with self.lock:
                html = self.pages.get(before, "<html><body></body></html>")
            return 200, {"Content-Type": "text/html; charset=utf-8"}, html.encode("utf-8")
        if method == "GET" and parsed.path.startswith("/file/"):
            name = parsed.path[len("/file/") :]
            with self.lock:
                item = self.files.get(name)
            if item is None:
                return 404, {"Content-Type": "text/plain"}, b"missing file"
            ctype, data = item
            return 200, {"Content-Type": ctype}, data
        return 404, {"Content-Type": "text/plain"}, b"Not Found"


class MockTlsProxy:
    """Minimal HTTP CONNECT proxy that terminates TLS and dispatches by Host."""

    def __init__(
        self,
        cert_path: Path,
        key_path: Path,
        dispatch: Callable[[str, str, str, dict[str, str], bytes], tuple[int, dict[str, str], bytes]],
    ) -> None:
        self.cert_path = cert_path
        self.key_path = key_path
        self.dispatch = dispatch
        self._stop = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(str(cert_path), str(key_path))

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        self._stop.set()
        with contextlib.suppress(OSError):
            self.sock.close()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _handle_conn(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(10)
            rf = conn.makefile("rb")
            request_line = rf.readline()
            if not request_line:
                return
            if request_line.startswith(b"CONNECT"):
                while True:
                    line = rf.readline()
                    if line in (b"\r\n", b"\n", b""):
                        break
                conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                rf.close()
                tls = self.ctx.wrap_socket(conn, server_side=True)
                self._serve_http(tls)
            else:
                self._send_response(
                    conn,
                    *self._dispatch_bytes(b"GET", b"/", {}, b""),
                )
        except Exception:
            return
        finally:
            with contextlib.suppress(OSError):
                conn.close()

    def _serve_http(self, tls: ssl.SSLSocket) -> None:
        tls.settimeout(30)
        rf = tls.makefile("rb")
        line = rf.readline()
        if not line:
            return
        try:
            method, target, _version = line.decode("latin1").strip().split(" ", 2)
        except ValueError:
            return
        headers: dict[str, str] = {}
        while True:
            hline = rf.readline()
            if hline in (b"\r\n", b"\n", b""):
                break
            if b":" in hline:
                k, v = hline.decode("latin1").split(":", 1)
                headers[k.strip().lower()] = v.strip()
        body = b""
        if headers.get("transfer-encoding", "").lower() == "chunked":
            chunks: list[bytes] = []
            while True:
                size_line = rf.readline().strip()
                size = int(size_line.split(b";")[0], 16)
                if size == 0:
                    rf.readline()
                    break
                chunks.append(rf.read(size))
                rf.read(2)
            body = b"".join(chunks)
        else:
            length = int(headers.get("content-length", "0") or "0")
            if length:
                body = rf.read(length)
        host = headers.get("host", "").split(":")[0].lower()
        status, resp_headers, resp_body = self._dispatch_bytes(method, target, headers, body, host=host)
        self._send_response(tls, status, resp_headers, resp_body)

    def _dispatch_bytes(
        self,
        method: str,
        target: str,
        headers: dict[str, str],
        body: bytes,
        *,
        host: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        if host is None:
            host = headers.get("host", "").split(":")[0].lower()
        return self.dispatch(host, method, target, headers, body)

    def _send_response(
        self,
        sock: socket.socket,
        status: int,
        headers: dict[str, str],
        body: bytes,
    ) -> None:
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found"}.get(
            status, "Error"
        )
        head = [f"HTTP/1.1 {status} {reason}"]
        for key, value in headers.items():
            head.append(f"{key}: {value}")
        head.append(f"Content-Length: {len(body)}")
        head.append("Connection: close")
        raw = ("\r\n".join(head) + "\r\n\r\n").encode("latin1") + body
        sock.sendall(raw)


class RunningBridge:
    def __init__(self, proc: subprocess.Popen[bytes], log_path: Path) -> None:
        self.proc = proc
        self.log_path = log_path

    def log_text(self) -> str:
        if self.log_path.exists():
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        return ""

    def stop(self, *, timeout: float = 12.0) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        return int(self.proc.returncode or 0)


class E2EHarness:
    def __init__(self, tmp_path: Path, cert_path: Path, key_path: Path) -> None:
        self.tmp_path = tmp_path
        self.cert_path = cert_path
        self.key_path = key_path
        self.atoll = MockAtollState()
        self.atoll_server = MockHttpServer(self.atoll)
        self.atoll_server.start()
        self.telegram = MockTelegramState()
        self.web = MockWebState()
        self._tg_handle = _tg_wrap_handle(self.telegram)
        self.proxy = MockTlsProxy(cert_path, key_path, self._dispatch)
        self.proxy.start()
        self.data_dir = tmp_path / "data"
        self.env_file = tmp_path / "bridge.env"
        self.write_env()

    def close(self) -> None:
        self.proxy.close()
        self.atoll_server.close()

    def _dispatch(
        self, host: str, method: str, target: str, headers: dict[str, str], raw: bytes
    ) -> tuple[int, dict[str, str], bytes]:
        if host == "api.telegram.org":
            return self._tg_handle(method, target, headers, raw)
        if host == "t.me":
            return self.web.handle(method, target, headers, raw)
        return 404, {"Content-Type": "text/plain"}, f"unknown host {host}".encode()

    def default_env(self) -> dict[str, str]:
        return {
            "ATOLL_BASE_URL": self.atoll_server.base_url,
            "ATOLL_TOKEN": self.atoll.token,
            "TELEGRAM_BOT_TOKEN": self.telegram.bot_token,
            "TELEGRAM_CHANNEL_USERNAME": self.web.channel,
            "PUBLIC_MIRROR_BASE_URL": "https://notes.example.com",
            "OWNER_TELEGRAM_USER_ID": "777",
            "DATA_DIR": str(self.data_dir),
            "ALBUM_DEBOUNCE_SECONDS": "0.3",
            "NOTIFY_POLL_SECONDS": "0",
            "LOG_LEVEL": "INFO",
        }

    def write_env(self, **overrides: str | None) -> Path:
        values = self.default_env()
        for key, value in overrides.items():
            if value is None:
                values.pop(key, None)
            else:
                values[key] = value
        lines = []
        for key, value in values.items():
            if any(ch in value for ch in " \t#\"'=$"):
                value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
            lines.append(f"{key}={value}")
        self.env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.env_file

    def _base_process_env(self, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.lower() not in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
        }
        env.update(
            {
                "HTTPS_PROXY": self.proxy.url,
                "https_proxy": self.proxy.url,
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
                "SSL_CERT_FILE": str(self.cert_path),
                "PYTHONUNBUFFERED": "1",
            }
        )
        if extra_env:
            for key, value in extra_env.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
        return env

    def run_cli(
        self,
        *args: str,
        extra_env: dict[str, str] | None = None,
        input_text: str | None = None,
        timeout: float = 120.0,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = [
            PYTHON,
            "-m",
            "tg_atoll_bridge",
            "--env-file",
            str(self.env_file),
            *args,
        ]
        return subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(cwd or self.tmp_path),
            env=self._base_process_env(extra_env),
            start_new_session=True,
        )

    def run_raw_cli(
        self,
        *args: str,
        extra_env: dict[str, str] | None = None,
        input_text: str | None = None,
        timeout: float = 60.0,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = [PYTHON, "-m", "tg_atoll_bridge", *args]
        return subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(cwd or self.tmp_path),
            env=self._base_process_env(extra_env),
            start_new_session=True,
        )

    def start_run(
        self,
        *,
        extra_env: dict[str, str] | None = None,
        name: str = "bridge.log",
    ) -> RunningBridge:
        log_path = self.tmp_path / name
        log_fh = log_path.open("wb")
        cmd = [
            PYTHON,
            "-m",
            "tg_atoll_bridge",
            "--env-file",
            str(self.env_file),
            "run",
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            cwd=str(self.tmp_path),
            env=self._base_process_env(extra_env),
        )
        log_fh.close()
        return RunningBridge(proc, log_path)

    def status_json(self) -> dict[str, Any]:
        result = self.run_cli("status")
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    def db_rows(self) -> list[dict[str, Any]]:
        conn = sqlite3.connect(str(self.data_dir / "bridge.db"))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM synced_posts ORDER BY tg_msg_id").fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def state_value(self, key: str) -> str | None:
        db_path = self.data_dir / "bridge.db"
        if not db_path.exists():
            return None
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
            return None if row is None else str(row[0])
        finally:
            conn.close()

    def wait_state(self, key: str, expected: str, *, timeout: float = 8.0) -> None:
        wait_until(
            lambda: self.state_value(key) == expected,
            timeout=timeout,
            message=f"{key} == {expected!r} (got {self.state_value(key)!r})",
        )

    def post_with_content(self, needle: str) -> dict[str, Any]:
        matches = [p for p in self.atoll.posts if needle in str(p.get("content", ""))]
        if not matches:
            contents = [p.get("content") for p in self.atoll.posts]
            raise AssertionError(f"No Atoll post containing {needle!r}; got {contents!r}")
        return matches[0]

    def upload_for_media_id(self, media_id: str) -> dict[str, Any]:
        for upload in self.atoll.uploads:
            if upload["id"] == media_id:
                return upload
        raise AssertionError(f"Unknown media id {media_id!r}")


def generate_tls_cert(directory: Path) -> tuple[Path, Path]:
    cert = directory / "mock-ca.pem"
    key = directory / "mock-ca-key.pem"
    if not shutil.which("openssl"):
        raise RuntimeError("openssl is required for the local TLS mock proxy")
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-sha256",
            "-nodes",
            "-days",
            "2",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-subj",
            "/CN=api.telegram.org",
            "-addext",
            "subjectAltName=DNS:api.telegram.org,DNS:t.me",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key
