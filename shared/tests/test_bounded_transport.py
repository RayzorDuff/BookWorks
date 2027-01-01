"""Network limits hold during a transfer (#7), against hostile loopback servers only."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.request import Request

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "shared"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from providers import AcquisitionRequest, ProviderError, provider_registry  # noqa: E402
from providers import bounded, bounded_http  # noqa: E402
from providers.arcgis_rest import ArcGISRESTClient  # noqa: E402
from providers.bounded_http import BoundedTransport, TransportLimitError, TransportLimits  # noqa: E402
from providers.usda_cdl import CropScapeClient  # noqa: E402
from shared.tests.offline_https import OfflineHTTPS  # noqa: E402

HOST = "127.0.0.1"


class Server(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.seen.append(self.path)
        name = self.path.split("?")[0].strip("/")
        try:
            getattr(self, "serve_" + name)()
        except OSError:
            pass  # the client hung up, which is what most of these tests want
        self.close_connection = True

    do_POST = do_GET

    def start(self, status=200, **headers):
        self.send_response(status)
        for key, value in {"Connection": "close", **headers}.items():
            self.send_header(key.replace("_", "-"), str(value))
        self.end_headers()
        self.wfile.flush()

    def serve_ok(self):
        self.start(Content_Length=11)
        self.wfile.write(b'{"ok":true}')

    def serve_endless(self):
        self.start()
        while True:
            self.wfile.write(b"x" * 65536)
            self.server.sent += 65536

    def serve_chunked(self):
        self.start(Transfer_Encoding="chunked")
        while True:
            self.wfile.write(b"1000\r\n" + b"x" * 4096 + b"\r\n")

    def serve_announced(self):
        self.start(Content_Length=10**12)

    def serve_drip(self):
        self.start()
        while True:
            self.wfile.write(b"x")
            time.sleep(.05)

    def serve_drip_headers(self):
        self.wfile.write(b"HTTP/1.1 200 OK\r\n")
        while True:
            self.wfile.write(b"X")
            time.sleep(.05)

    def serve_silent(self):
        self.start(Content_Length=5)
        self.server.release.wait(10)

    def serve_truncated(self):
        self.start(Content_Length=100)
        self.wfile.write(b"short")

    def serve_error(self):
        self.start(500)
        while True:
            self.wfile.write(b"e" * 4096)

    def serve_busy(self):
        self.start(503, Content_Length=0)

    def serve_loop(self):
        self.start(302, Location="/loop", Content_Length=0)

    def serve_once(self):
        self.start(302, Location="/ok", Content_Length=0)

    def serve_elsewhere(self):
        self.start(302, Location="http://example.invalid/ok", Content_Length=0)

    def serve_file(self):
        self.start(302, Location="file:///etc/hostname", Content_Length=0)

    def serve_secretive(self):
        self.start(302, Location="/ok?access_token=abc", Content_Length=0)


class TransportCase(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer((HOST, 0), Server)
        self.server.daemon_threads = True
        self.server.seen, self.server.sent, self.server.release = [], 0, threading.Event()
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.release.set)

    def url(self, path):
        return f"http://{HOST}:{self.server.server_port}/{path}"

    def transport(self, *, cancel=None, **limits):
        options = {"allowed_hosts": frozenset({HOST}), "min_interval_seconds": 0, "max_seconds": 5,
                   "request_timeout": 2, **limits}
        return BoundedTransport(TransportLimits(**options), cancel=cancel, loopback_fixture=True)

    def assertStops(self, reason, transport, path, *, within=2.0):
        started = time.monotonic()
        with self.assertRaises(TransportLimitError) as caught:
            transport.open(self.url(path)).read()
        self.assertLess(time.monotonic() - started, within)
        self.assertEqual(caught.exception.reason, reason)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(transport.usage()["stopped_by"], reason)


class LimitTests(TransportCase):
    def test_ordinary_response(self):
        transport = self.transport()
        with transport.open(Request(self.url("ok"), headers={"Accept": "application/json"}), timeout=90) as response:
            self.assertEqual((response.status, json.loads(response.read())), (200, {"ok": True}))
        usage = transport.usage()
        self.assertEqual((usage["requests"], usage["hosts"], usage["stopped_by"]), (1, [HOST], None))
        self.assertGreater(usage["bytes_received"], 11)  # headers count too
        self.assertNotIn("/ok", json.dumps(usage))

    def test_bytes_stop_during_the_transfer(self):
        for path in ("endless", "chunked"):
            with self.subTest(path):
                transport = self.transport(max_bytes=200_000)
                self.assertStops("bytes", transport, path)
                self.assertLessEqual(transport.bytes_received, 200_001)
        self.assertLess(self.server.sent, 50_000_000)

    def test_announced_length_is_refused_before_the_body(self):
        transport = self.transport(max_bytes=10_000)
        self.assertStops("bytes", transport, "announced")
        self.assertLess(transport.bytes_received, 1000)

    def test_error_bodies_are_bounded_too(self):
        transport = self.transport(max_bytes=50_000)
        with self.assertRaises(HTTPError) as caught:
            transport.open(self.url("error"))
        with self.assertRaises(TransportLimitError):
            caught.exception.read()

    def test_slow_trickle_cannot_outlast_the_deadline(self):
        for path in ("drip", "drip_headers"):
            with self.subTest(path):
                self.assertStops("time", self.transport(max_seconds=.5), path, within=1.5)

    def test_silence_times_out_and_truncation_is_an_error(self):
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            self.transport(request_timeout=.3).open(self.url("silent"), timeout=60).read()
        self.assertLess(time.monotonic() - started, 1.5)
        for amount in (None, 64):
            response = self.transport().open(self.url("truncated"))
            with self.subTest(amount), self.assertRaisesRegex(ProviderError, "announced length"):
                while response.read(amount):
                    pass

    def test_cancellation_interrupts_a_blocked_read(self):
        cancel = threading.Event()
        threading.Timer(.2, cancel.set).start()
        self.assertStops("cancelled", self.transport(cancel=cancel), "silent", within=1.0)

    def test_requests_and_spacing_count_failures(self):
        transport = self.transport(max_requests=3, min_interval_seconds=.15)
        started = time.monotonic()
        for _ in range(3):
            with self.assertRaises(HTTPError):
                transport.open(self.url("busy"))
        self.assertGreaterEqual(time.monotonic() - started, .3)
        self.assertStops("requests", transport, "ok")
        self.assertEqual(len(self.server.seen), 3)

    def test_spacing_cannot_outlast_the_deadline(self):
        transport = self.transport(min_interval_seconds=60, max_seconds=.4)
        transport.open(self.url("ok")).read()
        self.assertStops("time", transport, "ok", within=1.0)

    def test_transport_stays_closed(self):
        transport = self.transport(max_bytes=1000)
        self.assertStops("bytes", transport, "endless")
        self.assertStops("bytes", transport, "ok")
        self.assertEqual(self.server.seen, ["/endless"])


class DestinationTests(TransportCase):
    def test_redirects(self):
        transport = self.transport()
        self.assertEqual(transport.open(self.url("once")).read(), b'{"ok":true}')
        self.assertEqual((transport.requests, transport.redirects), (2, 1))
        self.assertStops("redirects", self.transport(max_redirects=2), "loop")
        self.assertStops("host", self.transport(), "elsewhere")
        self.assertStops("credentials", self.transport(), "secretive")
        transport = self.transport()
        with self.assertRaises((TransportLimitError, HTTPError)):
            transport.open(self.url("file"))
        self.assertEqual(transport.requests, 1)

    def test_only_https_to_public_addresses_outside_fixtures(self):
        limits = TransportLimits(allowed_hosts=frozenset({HOST, "data.example"}))
        with self.assertRaises(TransportLimitError) as caught:
            BoundedTransport(limits).open(self.url("ok"))
        self.assertEqual(caught.exception.reason, "scheme")
        for address in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "fd00::1"):
            family = socket.AF_INET6 if ":" in address else socket.AF_INET
            found = [(family, socket.SOCK_STREAM, 6, "", (address, 443))]
            with self.subTest(address), mock.patch.object(bounded_http.socket, "getaddrinfo", return_value=found):
                with self.assertRaises(TransportLimitError) as caught:
                    BoundedTransport(limits).open("https://data.example/x")
                self.assertEqual(caught.exception.reason, "address")
        self.assertEqual(self.server.seen, [])

    def test_slow_name_lookup_is_abandoned(self):
        release = threading.Event()
        self.addCleanup(release.set)
        with mock.patch.object(bounded_http.socket, "getaddrinfo", lambda *a, **k: release.wait(10) or []):
            self.assertStops("time", self.transport(max_seconds=.3), "ok", within=1.0)

    def test_credentials_and_bad_limits_are_refused(self):
        for request in (Request(self.url("ok"), headers={"Authorization": "Bearer x"}),
                        Request(self.url("ok"), headers={"Cookie": "a=b"}),
                        Request(self.url("ok?api_key=x"))):
            with self.assertRaises(TransportLimitError) as caught:
                self.transport().open(request)
            self.assertEqual(caught.exception.reason, "credentials")
            self.assertNotIn("Bearer", str(caught.exception))
        for bad in ({"allowed_hosts": frozenset()}, {"allowed_hosts": frozenset({"*.gov"})},
                    {"max_bytes": 0}, {"max_seconds": 0}, {"min_interval_seconds": -1}):
            with self.subTest(bad), self.assertRaises(ValueError):
                TransportLimits(**{"allowed_hosts": frozenset({"a.example"}), **bad})

    def test_environment_proxy_is_ignored(self):
        with mock.patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9"}):
            self.assertEqual(self.transport().open(self.url("ok")).status, 200)


class EncryptedTests(unittest.TestCase):
    """The same limits over real TLS, to a local server answering for public names."""

    def setUp(self):
        self.remote = OfflineHTTPS(self, {"data.example"})
        self.limits = TransportLimits(allowed_hosts=frozenset({"data.example", "other.example"}),
                                      max_bytes=50_000, min_interval_seconds=0)

    def test_certificate_is_checked_against_the_host(self):
        self.remote.answer(lambda *_: (200, {}, b"ok"))
        transport = self.remote.transport(self.limits)
        self.assertTrue(transport.loopback_only)
        self.assertFalse(BoundedTransport(self.limits).loopback_only)
        self.assertEqual(transport.open("https://data.example/x").read(), b"ok")
        with self.assertRaisesRegex(URLError, "CERTIFICATE_VERIFY_FAILED"):
            self.remote.transport(self.limits).open("https://other.example/x")  # not named in the certificate
        with self.assertRaisesRegex(URLError, "CERTIFICATE_VERIFY_FAILED"):
            BoundedTransport(self.limits, loopback_fixture=True).open("https://data.example/x")  # not trusted
        self.assertEqual(len(self.remote.seen), 1)

    def test_bytes_stop_during_an_encrypted_transfer(self):
        self.remote.answer(lambda *_: (200, {"Transfer-Encoding": "identity", "Content-Length": ""}, b"x" * 5_000_000))
        transport = self.remote.transport(self.limits)
        with self.assertRaises(TransportLimitError) as caught:
            transport.open("https://data.example/x").read()
        self.assertEqual(caught.exception.reason, "bytes")
        self.assertLessEqual(transport.bytes_received, 50_001)


class ProviderTests(TransportCase):
    def test_clients_work_and_cannot_retry_past_a_limit(self):
        payload, _ = ArcGISRESTClient(self.transport().open)._get_json(self.url("ok"))
        self.assertEqual(payload, {"ok": True})
        transport = self.transport(max_bytes=1000)
        with self.assertRaises(TransportLimitError):
            ArcGISRESTClient(transport.open)._get_json(self.url("endless"))
        transport = self.transport(max_requests=1)
        client = CropScapeClient(transport.open, sleeper=lambda _: None)
        with mock.patch("providers.usda_cdl.CDL_STAT_URL", self.url("busy")), \
                self.assertRaises(TransportLimitError) as caught:
            client.statistics(2023, [(0, 0), (1, 0), (1, 1)])
        self.assertEqual(caught.exception.reason, "requests")
        self.assertEqual(len([p for p in self.server.seen if p.startswith("/busy")]), 1)

    def test_listed_providers_route_every_call_through_the_transport(self):
        registry = provider_registry()
        operations = {"fema-nfhl": ("describe_layer", {}), "usfws-nwi": ("describe_layer", {}),
                      "usda-naip": ("describe_layer", {}), "usgs-3dhp": ("describe_layer", {"dataset": "flowlines"}),
                      "usda-ssurgo": ("query_bbox", {"bbox": [-100.01, 40.0, -100.0, 40.01]}),
                      "usgs-3dep": ("query_point", {"point": [-100.0, 40.0]}),
                      "usda-cdl": ("query_bbox", {"bbox": [-100.01, 40.0, -100.0, 40.01], "years": [2023]}),
                      "noaa-swdi": ("download_dataset", {"dataset": "nx3hail", "start_date": "2023-01-01",
                                                         "end_date": "2023-01-31"})}
        aoi = {"id": "invented", "bounds": [-100.01, 40.0, -100.0, 40.01]}
        self.assertEqual(set(operations), set(bounded.BOUNDED_PROVIDERS))

        def refuse(*_, **__):
            raise AssertionError("bypassed the transport")

        for name, (operation, parameters) in operations.items():
            transport = BoundedTransport(TransportLimits(allowed_hosts=bounded.bounded_hosts(name),
                                                         min_interval_seconds=0, max_requests=5))
            provider = bounded.bounded_provider(name, transport)
            self.assertIs(type(provider), type(registry[name]))
            with self.subTest(name), tempfile.TemporaryDirectory() as directory, \
                    mock.patch("urllib.request.urlopen", refuse), \
                    mock.patch.object(transport, "connect", side_effect=OSError("offline fixture")):
                with self.assertRaises(ProviderError):
                    provider.execute(AcquisitionRequest("job", name, operation, parameters, Path(directory),
                                                        aoi=aoi if name == "noaa-swdi" else None))
                self.assertGreaterEqual(transport.requests, 1)
                self.assertIsNone(transport.violation)  # so the host list matches what the adapter calls

    def test_every_other_provider_is_refused(self):
        for name in set(provider_registry()) - set(bounded.BOUNDED_PROVIDERS):
            with self.subTest(name), self.assertRaisesRegex(ProviderError, "cannot run with enforced"):
                bounded.bounded_provider(name, self.transport())


if __name__ == "__main__":
    unittest.main()
