from __future__ import annotations

import json
import ipaddress
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import unquote, urlsplit


class _Handler(BaseHTTPRequestHandler):
    packet_root: Path
    packet_name: str
    expected_run_id: str
    notes_lock = threading.Lock()
    max_note_bytes = 64 * 1024

    def log_message(self, format: str, *args: object) -> None:
        print(f"review-server: {format % args}")

    def do_GET(self) -> None:  # noqa: N802
        """Serve only the selected packet's immutable static files."""
        request_path = unquote(urlsplit(self.path).path)
        packet_prefix = f"/{self.packet_name}"
        if request_path in {packet_prefix, f"{packet_prefix}/"}:
            relative = Path("index.html")
        elif request_path.startswith(f"{packet_prefix}/"):
            relative = Path(request_path[len(packet_prefix) + 1:])
        else:
            self.send_error(404)
            return

        packet_path = (self.packet_root / self.packet_name).resolve()
        target = (packet_path / relative).resolve()
        if target != packet_path and packet_path not in target.parents:
            self.send_error(403)
            return
        if not target.is_file():
            self.send_error(404)
            return

        try:
            body = target.read_bytes()
        except OSError:
            self.send_error(404)
            return
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/review-notes":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > self.max_note_bytes:
                raise ValueError(f"request body must be 1..{self.max_note_bytes} bytes")
            if self.headers.get_content_type() != "application/json":
                raise ValueError("Content-Type must be application/json")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("request payload must be an object")
            required = ["note_id", "run_id", "reviewer", "action", "comment", "created_at"]
            missing = [key for key in required if not payload.get(key)]
            if missing:
                raise ValueError(f"missing fields: {', '.join(missing)}")
            if payload["run_id"] != self.expected_run_id:
                raise ValueError("note run_id does not match served packet")
            for key in required:
                if len(str(payload[key])) > 10_000:
                    raise ValueError(f"field is too long: {key}")
            notes = self.packet_root / self.packet_name / "review_notes.jsonl"
            with self.notes_lock, notes.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
            body = json.dumps({"status": "ok", "note_id": payload["note_id"]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:
            body = json.dumps({"status": "error", "message": str(exc)}).encode("utf-8")
            self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


class _LoopbackThreadingHTTPServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


def serve(packet: Path, host: str = "127.0.0.1", port: int = 8765) -> None:
    normalized_host = host.strip().strip("[]")
    if normalized_host != "localhost":
        try:
            if not ipaddress.ip_address(normalized_host).is_loopback:
                raise ValueError("review server may bind only to a loopback address")
        except ValueError as exc:
            if "loopback" in str(exc):
                raise
            raise ValueError("review server host must be localhost or a loopback IP") from exc
    packet = packet.expanduser().resolve()
    if not (packet / "index.html").exists():
        raise FileNotFoundError(f"review packet is missing index.html: {packet}")
    handler = type("ReviewHandler", (_Handler,), {})
    handler.packet_root = packet.parent
    handler.packet_name = packet.name
    manifest = json.loads((packet / "review_manifest.json").read_text(encoding="utf-8"))
    handler.expected_run_id = str(manifest["source_run_id"])
    server = _LoopbackThreadingHTTPServer((host, port), handler)
    print(f"Review packet: http://{host}:{port}/{packet.name}/index.html")
    print("Press Ctrl-C to stop. Notes are appended to review_notes.jsonl.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
