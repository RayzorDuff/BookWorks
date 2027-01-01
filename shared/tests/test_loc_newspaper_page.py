"""Library of Congress known-page adapter, against invented responses only (#11)."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from dataclasses import replace

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT, ROOT / "shared"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from providers import AcquisitionRequest, ProviderError, provider_registry  # noqa: E402
from providers.base import ProviderSchemaError  # noqa: E402
from providers.bounded import BOUNDED_PROVIDERS  # noqa: E402
from providers.bounded_http import BoundedTransport  # noqa: E402
from providers.loc_newspaper_page import CATALOG, FILES, LIMITS, LocNewspaperPageProvider  # noqa: E402
from shared.tests.offline_https import OfflineHTTPS  # noqa: E402

FIXTURES = ROOT / "shared/fixtures/loc-newspaper-page"
PAGE = {"lccn": "sn00000000", "issue_date": "1901-04-05", "edition": 1, "page": 3}


class Clock(threading.Event):
    """Waiting moves this clock instead of taking time."""

    def __init__(self):
        super().__init__()
        self.now = 0.0

    def wait(self, timeout=None):
        self.now += timeout or 0
        return self.is_set()


def jpeg(shade=240):
    out = io.BytesIO()
    Image.new("L", (42, 15), shade).save(out, "JPEG")
    return out.getvalue()


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Path(folder.name)
        self.issue = json.loads((FIXTURES / "issue.json").read_text())
        self.item, self.segment = self.issue["item"], self.issue["segments"][2]
        self.image, self.image_type = jpeg(), "image/jpeg"
        self.alto, self.alto_type = (FIXTURES / "page-3.alto.xml").read_bytes(), "text/xml"
        self.override = {}
        self.times = []
        self.remote = OfflineHTTPS(self, {CATALOG, FILES})
        self.remote.answer(self.respond)

    def respond(self, host, path, query):
        self.times.append(self.clock.now)
        kind = "issue" if host == CATALOG else "text" if path.startswith("/text-services/") else "image"
        if kind in self.override:
            return self.override[kind]
        return 200, *{"issue": ({"Content-Type": "application/json; charset=utf-8"}, json.dumps(self.issue).encode()),
                      "text": ({"Content-Type": self.alto_type}, self.alto),
                      "image": ({"Content-Type": self.image_type}, self.image)}[kind]

    def acquire(self, **parameters):
        self.clock = Clock()
        transport = self.remote.transport(LIMITS, self.clock, monotonic=lambda: self.clock.now)
        return LocNewspaperPageProvider(transport).execute(AcquisitionRequest(
            "invented-page", "loc-newspaper-page", "download_document", {**PAGE, **parameters}, self.archive))

    def assertRefused(self, pattern, error=ProviderError, **parameters):
        with self.assertRaisesRegex(error, pattern) as caught:
            self.acquire(**parameters)
        self.assertEqual(list(self.archive.rglob("*")), [])
        return caught.exception

    def record(self, result):
        return json.loads(result.artifacts[-1].read_text())


class AcquisitionTests(Case):
    def test_page_is_stored_exactly_with_separate_provenance(self):
        result = self.acquire()
        self.assertEqual(result.status, "completed")
        issue, image, text, _ = result.artifacts
        self.assertEqual(json.loads(issue.read_bytes()), self.issue)
        self.assertEqual((image.read_bytes(), text.read_bytes()), (self.image, self.alto))
        record = self.record(result)
        self.assertEqual(record["identifiers"], {"archive": "Library of Congress", **PAGE})
        for entry in (*record["evidence"].values(), record["ocr"]):
            stored = (image.parent / entry["file"]).read_bytes()
            self.assertEqual((entry["sha256"], entry["size_bytes"]), (hashlib.sha256(stored).hexdigest(), len(stored)))
            self.assertIn(entry["sha256"][:12], entry["file"])
        ocr = record["ocr"]
        self.assertEqual(ocr["software"], [{"name": "Invented OCR", "version": "0.0"}])
        self.assertEqual(ocr["page_image_sha256"], record["evidence"]["page_image"]["sha256"])
        self.assertIn(b'CONTENT="l5."', text.read_bytes())  # the misreading is kept
        self.assertIsNone(record["interpretation"])
        self.assertEqual(record["rights"]["stated"], {"rights": ["Invented content; no rights reserved."]})
        self.assertIsNone(record["rights"]["redistribution_allowed"])
        self.assertRegex(result.metadata["retrieved_at"], r"[+]00:00$")

    def test_requests_are_few_exact_and_six_seconds_apart(self):
        self.acquire()
        self.assertEqual(self.remote.seen, [
            (CATALOG, "/resource/sn00000000/1901-04-05/ed-1/?fo=json"),
            (FILES, "/image-services/iiif/service:invented:page3/full/pct:25/0/default.jpg"),
            (FILES, "/text-services/word-coordinates-service?segment=%2Fservice%2Finvented%2Fpage3.xml&format=alto_xml")])
        gaps = [later - earlier for earlier, later in zip(self.times, self.times[1:])]
        self.assertTrue(all(gap >= 6 for gap in gaps), gaps)

    def test_best_listed_image_is_chosen(self):
        self.segment["files"].append({"url": f"https://{FILES}/storage-services/invented/3.jp2", "mimetype": "image/jp2"})
        self.image, self.image_type = b"\x00\x00\x00\x0cjP  \r\n\x87\ninvented", "image/jp2"
        self.assertEqual(self.acquire().artifacts[1].suffix, ".jp2")

    def test_repeated_changed_and_restored_pages(self):
        first = self.acquire()
        self.assertEqual(first.metadata["comparison"]["status"], "first")
        self.issue["timestamp"] += 60  # the record changes on every request; the page has not
        again = self.acquire()
        self.assertEqual(again.metadata["comparison"]["status"], "repeated")
        self.assertEqual(again.artifacts[1:3], first.artifacts[1:3])

        original, self.image = self.image, jpeg(90)
        changed = self.acquire()
        self.assertEqual((changed.metadata["comparison"]["status"], changed.metadata["comparison"]["changed"]),
                         ("changed", ["page_image"]))
        self.assertEqual(first.artifacts[1].read_bytes(), original)
        self.assertEqual(changed.artifacts[1].read_bytes(), self.image)
        self.image = original
        self.assertEqual(self.acquire().metadata["comparison"]["status"], "repeated")
        self.item["rights"] = ["Different statement."]
        self.assertIn("rights", self.acquire().metadata["comparison"]["changed"])

    def test_missing_ocr_is_partial_and_unstated_software_is_not_invented(self):
        self.alto = self.alto.replace(b"<softwareName>Invented OCR</softwareName>", b"")
        ocr = self.record(self.acquire())["ocr"]
        self.assertEqual((ocr["software"], ocr["software_stated"]), ([], False))
        del self.segment["fulltext_service"]
        result = self.acquire()
        self.assertEqual(result.status, "partial")
        self.assertIsNone(self.record(result)["ocr"])
        self.assertEqual(result.metadata["comparison"]["changed"], ["ocr"])


class RefusalTests(Case):
    def test_wrong_or_missing_issue_and_page(self):
        original = deepcopy(self.item)
        for field, value, message in (
            ("number_lccn", ["sn99999999"], "different newspaper"), ("number_lccn", None, "different newspaper"),
            ("number_lccn", [7], "not text"), ("date_issued", "1901-04-06", "different date"),
            ("date_issued", None, "different date"), ("number_edition", ["2"], "different edition")):
            with self.subTest(field=field, value=value):
                self.item.clear()
                self.item.update({**original, field: value})
                self.assertRefused(message, ProviderSchemaError)
        self.item.clear()
        self.item.update(original)
        self.assertRefused("does not exist: the issue has 4", page=5)
        self.override["issue"] = (404, {}, b"")
        self.assertRefused("issue record was not found")
        for body in (b"[]", b"{}", b'{"item": {}, "segments": []}', b"not json"):
            self.override["issue"] = (200, {"Content-Type": "application/json"}, body)
            self.assertRefused("issue record", ProviderSchemaError)

    def test_rights_must_be_stated_or_reviewed(self):
        del self.item["rights"]
        self.assertRefused("states no rights")
        self.assertEqual(len(self.remote.seen), 1)  # no page file was requested
        record = self.record(self.acquire(allow_unstated_rights=True))
        self.assertEqual(record["rights"]["stated"], {})
        self.assertIsNone(record["rights"]["redistribution_allowed"])

    def test_restricted_or_unclear_access(self):
        for value in (True, None, "false"):
            self.item["access_restricted"] = value
            self.assertRefused("restricted", allow_unstated_rights=True)
        del self.item["access_restricted"]
        self.assertRefused("restricted")

    def test_page_files_must_be_on_the_documented_host(self):
        entry = self.segment["files"][0][0]
        for url in ("https://example.invalid/3.jpg", "http://tile.loc.gov/3.jpg", "https://tile.loc.gov@example.invalid/3.jpg",
                    "https://tile.loc.gov:8443/3.jpg", "//tile.loc.gov/3.jpg", None):
            with self.subTest(url):
                entry["url"] = url
                self.assertRefused("not an https address", ProviderSchemaError)
        self.segment["files"] = []
        self.assertRefused("no image", ProviderSchemaError)

    def test_text_address_must_be_the_text_service(self):
        for url in (f"https://{FILES}/other?segment=a", f"https://{FILES}/text-services/word-coordinates-service"):
            self.segment["fulltext_service"] = url
            self.assertRefused("text-service address", ProviderSchemaError)

    def test_redirects_cannot_leave_the_library(self):
        self.override["image"] = (302, {"Location": "https://example.invalid/3.jpg"}, b"")
        self.assertRefused("not in the allowed hosts")

    def test_captcha_rate_limit_and_server_errors(self):
        for kind in ("issue", "image", "text"):
            with self.subTest(kind):
                self.override = {kind: (200, {"Content-Type": "text/html"}, b"<html>Are you human?</html>")}
                self.assertFalse(self.assertRefused("CAPTCHA").retryable)
                self.override = {kind: (429, {}, b"")}
                self.assertFalse(self.assertRefused("wait at least an hour").retryable)
                self.override = {kind: (503, {}, b"")}
                self.assertTrue(self.assertRefused("HTTP 503").retryable)

    def test_files_must_be_what_they_claim(self):
        good = self.image
        self.image = b"<html></html>"
        self.assertRefused("not really image/jpeg", ProviderSchemaError)
        self.image = b""
        self.assertRefused("empty", ProviderSchemaError)
        self.image, self.image_type = good, "image/png"
        self.assertRefused("unexpected type", ProviderSchemaError)
        self.image_type = "image/jpeg"
        bomb = b'<!DOCTYPE a [<!ENTITY b "c">]><alto><Page/></alto>'
        for text, message in ((b"plain words", "not XML"), (b"<hocr/>", "not ALTO"), (b"<alto/>", "not ALTO"),
                              (bomb, "document type"), (bomb.decode().encode("utf-16"), "not XML")):
            with self.subTest(message):
                self.alto = text
                self.assertRefused(message, ProviderSchemaError)

    def test_parameters_are_checked_before_any_request(self):
        for bad in ({"lccn": "../etc"}, {"lccn": "sn00000000/x"}, {"issue_date": "April 5"}, {"page": 0}, {"page": "3"},
                    {"page": True}, {"edition": 0}, {"url": "https://example.invalid"}, {"allow_unstated_rights": "yes"}):
            with self.subTest(bad):
                self.assertRefused("must|unknown", **bad)
        self.assertEqual(self.remote.seen, [])


class DisabledTests(Case):
    def test_it_cannot_be_selected_or_run_live(self):
        self.assertNotIn(LocNewspaperPageProvider.name, provider_registry())
        self.assertNotIn(LocNewspaperPageProvider.name, BOUNDED_PROVIDERS)
        with self.assertRaisesRegex(ProviderError, "disabled"):
            LocNewspaperPageProvider(BoundedTransport(LIMITS))
        request = AcquisitionRequest("j", "loc-newspaper-page", "download_document", PAGE, self.archive)
        with self.assertRaisesRegex(ProviderError, "disabled"):
            LocNewspaperPageProvider().execute(request)
        planned = LocNewspaperPageProvider().execute(replace(request, dry_run=True))
        self.assertEqual(planned.metadata["request_url"], f"https://{CATALOG}/resource/sn00000000/1901-04-05/ed-1/?fo=json")
        self.assertEqual((self.remote.seen, planned.artifacts), ([], []))

    def test_looser_limits_are_refused(self):
        for limits, message in ((replace(LIMITS, min_interval_seconds=1), "6 seconds"),
                                (replace(LIMITS, allowed_hosts=LIMITS.allowed_hosts | {"example.invalid"}), "hosts")):
            with self.assertRaisesRegex(ProviderError, message):
                LocNewspaperPageProvider(self.remote.transport(limits))


if __name__ == "__main__":
    unittest.main()
