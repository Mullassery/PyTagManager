"""The TLS collection endpoint with clients that never finish the handshake."""

from __future__ import annotations

import http.client
import shutil
import socket
import ssl
import subprocess
import threading
import time

import pytest
from pytagmanager.ingest import http as ingest_http
from pytagmanager.ingest.http import create_server, make_ssl_context
from pytagmanager.ingest.service import IngestConfig, IngestService


@pytest.fixture
def tls_server(tmp_path):
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.skip("needs openssl to make a certificate")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True, timeout=30,
    )
    server = create_server(
        IngestService(IngestConfig()), port=0, ssl_context=make_ssl_context(str(cert), str(key))
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()
    thread.join(5)


def _health(port: int) -> int:
    context = ssl._create_unverified_context()  # a throwaway certificate
    connection = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=context)
    try:
        connection.request("GET", "/healthz")
        return connection.getresponse().status
    finally:
        connection.close()


def test_silent_clients_do_not_block_others(tls_server):
    silent = [socket.create_connection(("127.0.0.1", tls_server), timeout=5) for _ in range(3)]
    try:
        time.sleep(0.2)  # let the server accept them first
        assert _health(tls_server) == 200
    finally:
        for sock in silent:
            sock.close()


def test_silent_client_is_disconnected(tls_server, monkeypatch):
    monkeypatch.setattr(ingest_http, "TLS_HANDSHAKE_TIMEOUT", 0.2)
    with socket.create_connection(("127.0.0.1", tls_server), timeout=5) as sock:
        assert sock.recv(1) == b""


def test_plain_http_is_dropped_and_the_server_goes_on(tls_server, capfd):
    with socket.create_connection(("127.0.0.1", tls_server), timeout=5) as sock:
        sock.sendall(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n")
        sock.settimeout(5)
        try:
            answer = sock.recv(100)
        except ConnectionResetError:
            answer = b""
        assert b"200" not in answer
    assert _health(tls_server) == 200
    assert "Traceback" not in capfd.readouterr().err
