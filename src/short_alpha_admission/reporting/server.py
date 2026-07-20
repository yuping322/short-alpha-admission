from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class _Handler(BaseHTTPRequestHandler):
    packet_root: Path
    packet_name: str
    expected_run_id: str
    notes_lock = threading.Lock()

    def log_message(self, format: str, *args: object) -> None:
        print(f"review-server: {format % args}")

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/review-notes":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            required = ["note_id", "run_id", "reviewer", "action", "comment", "created_at"]
            missing = [key for key in required if not payload.get(key)]
            if missing:
                raise ValueError(f"missing fields: {', '.join(missing)}")
            if payload["run_id"] != self.expected_run_id:
                raise ValueError("note run_id does not match served packet")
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


def serve(packet: Path, host: str = "127.0.0.1", port: int = 8765) -> None:
    packet = packet.expanduser().resolve()
    if not (packet / "index.html").exists():
        raise FileNotFoundError(f"review packet is missing index.html: {packet}")
    handler = type("ReviewHandler", (_Handler,), {})
    handler.packet_root = packet.parent
    handler.packet_name = packet.name
    manifest = json.loads((packet / "review_manifest.json").read_text(encoding="utf-8"))
    handler.expected_run_id = str(manifest["source_run_id"])
    server = ThreadingHTTPServer((host, port), handler)
    print(f"Review packet: http://{host}:{port}/{packet.name}/index.html")
    print("Press Ctrl-C to stop. Notes are appended to review_notes.jsonl.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
