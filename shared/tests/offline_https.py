"""A loopback HTTPS server standing in for public hosts, so real adapters run offline.

Name lookups are redirected to the server and its throwaway certificate is
trusted by one transport only. The transport is a loopback fixture, so it
refuses any address outside this machine even if the redirection is missing.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
from typing import Any, Callable
import unittest
from unittest import mock
from urllib.parse import urlsplit

from providers import bounded_http
from providers.bounded_http import BoundedTransport, TransportLimits

Route = Callable[[str, str, str], tuple[int, dict[str, str], bytes]]


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_: Any) -> None:
        pass

    def do_GET(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        query = self.rfile.read(length).decode() if length else urlsplit(self.path).query
        host, path = self.headers["Host"].split(":")[0].lower(), urlsplit(self.path).path
        self.server.seen.append((host, self.path))
        status, headers, body = self.server.route(host, path, query)
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass  # a limit closed the connection

    do_POST = do_GET


class OfflineHTTPS:
    """Start with the host names to impersonate; set `route` to answer requests."""

    def __init__(self, case: unittest.TestCase, hosts: set[str] | frozenset[str]) -> None:
        openssl = shutil.which("openssl")
        if not openssl:
            case.skipTest("openssl is not installed")
        folder = tempfile.TemporaryDirectory()
        case.addCleanup(folder.cleanup)
        base = Path(folder.name)
        config, self.certificate, key = base / "c.cnf", base / "c.pem", base / "k.pem"
        names = ",".join(f"DNS:{host}" for host in sorted(hosts))
        config.write_text(
            "[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\nCN=offline fixture\n"
            "[ext]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,digitalSignature,keyCertSign\n"
            f"subjectKeyIdentifier=hash\nsubjectAltName={names}\n")
        subprocess.run([openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt",
                        "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2", "-config", config,
                        "-keyout", key, "-out", self.certificate], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.certificate, key)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *_: None
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.server.seen = []
        self.server.route = lambda *_: (404, {}, b"")
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        address = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", self.server.server_port))]
        patch = mock.patch.object(bounded_http.socket, "getaddrinfo", lambda *_, **__: address)
        patch.start()
        case.addCleanup(patch.stop)

    @property
    def seen(self) -> list[tuple[str, str]]:
        return self.server.seen

    def answer(self, route: Route) -> None:
        self.server.route = route

    def transport(self, limits: TransportLimits, cancel: threading.Event | None = None, **options: Any) -> BoundedTransport:
        transport = BoundedTransport(limits, cancel=cancel, loopback_fixture=True, **options)
        transport._context.load_verify_locations(self.certificate)
        return transport
