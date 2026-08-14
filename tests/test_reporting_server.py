from __future__ import annotations

import json
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from socket import socket

import pytest

from short_alpha_admission.reporting.server import serve


def _free_port() -> int:
    with socket() as probe:
        try:
            probe.bind(("127.0.0.1", 0))
        except PermissionError as exc:
            pytest.skip(f"network sockets are unavailable in this environment: {exc}")
        return int(probe.getsockname()[1])


def _connect_when_ready(port: int, timeout: float = 2.0) -> HTTPConnection:
    deadline = time.monotonic() + timeout
    while True:
        connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            connection.connect()
            return connection
        except ConnectionRefusedError:
            connection.close()
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def test_review_server_serves_packet_files_and_rejects_traversal(tmp_path: Path) -> None:
    packet = tmp_path / "packet"
    packet.mkdir()
    (packet / "index.html").write_text("<h1>review</h1>", encoding="utf-8")
    (packet / "review_manifest.json").write_text(
        json.dumps({"source_run_id": "run-1"}), encoding="utf-8",
    )
    port = _free_port()
    thread = threading.Thread(target=serve, args=(packet, "127.0.0.1", port), daemon=True)
    thread.start()

    connection = _connect_when_ready(port)
    connection.request("GET", "/packet/index.html")
    response = connection.getresponse()
    assert response.status == 200
    assert response.read() == b"<h1>review</h1>"
    connection.close()

    connection = _connect_when_ready(port)
    connection.request("GET", "/packet/../review_manifest.json")
    response = connection.getresponse()
    assert response.status in {403, 404}
    connection.close()
