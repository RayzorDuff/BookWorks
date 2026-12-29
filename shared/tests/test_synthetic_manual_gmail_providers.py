"""Offline tests for the manual-review and Gmail adapters. All data is invented."""
import base64
from pathlib import Path
import tempfile
import unittest

import yaml

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.gmail import GmailProvider
from shared.providers.gmail_api import GmailApiClient
from shared.providers.gmail_archive import GmailMessageArchive
from shared.providers.manual import ManualAcquisitionProvider


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_provider(self, provider, operation, parameters):
        return provider.execute(AcquisitionRequest(
            "job-synthetic", provider.name, operation, parameters, self.root))


class ManualTests(_Base):
    PARAMS = {"state": "CO", "county": "Sample", "owner_name": "Example, Avery", "owner_id": "owner-x",
              "owner_definition_id": "def-x", "parcel_search_url": "https://example.invalid/search"}

    def search(self):
        return self.run_provider(ManualAcquisitionProvider(), "search_property_owner", dict(self.PARAMS))

    def complete(self, **changes):
        self.assertEqual(self.search().status, "awaiting_review")
        sheet = next(self.root.rglob("manual-review.yml"))
        data = yaml.safe_load(sheet.read_text())
        (sheet.parent / "saved.html").write_text("<html>invented evidence</html>")
        data["status"] = "completed"
        data["review"].update(reviewer="Sample Reviewer", reviewed_at="2000-01-01", outcome="matches_found")
        data["results"] = [{"observed_names": ["Example, Avery"], "parcel_number": "999900000001",
                            "property_address": "100 Example Road", "evidence_file": "saved.html"}]
        data.update(changes)
        sheet.write_text(yaml.safe_dump(data))

    def test_imports_completed_review(self):
        self.complete()
        result = self.search()
        self.assertEqual(result.status, "completed")
        [candidate] = result.property_candidates
        self.assertEqual(candidate["identifiers"]["parcel_number"], "999900000001")
        self.assertEqual(candidate["ownership"]["matches"][0]["match_basis"], "manual_review")

    def test_missing_or_escaping_evidence_fails_closed(self):
        for name, message in (("absent.pdf", "does not exist"), ("../outside.pdf", "relative path")):
            with self.subTest(name):
                self.complete(results=[{"observed_names": ["X"], "parcel_number": "1", "evidence_file": name}])
                with self.assertRaisesRegex(ProviderError, message):
                    self.search()
                next(self.root.rglob("manual-review.yml")).unlink()

    def test_unrecognized_worksheet_fails_closed(self):
        self.search()
        next(self.root.rglob("manual-review.yml")).write_text("- not\n- a mapping\n")
        with self.assertRaisesRegex(ProviderError, "YAML mapping"):
            self.search()


class FakeHTTP:
    def __init__(self, payload, status=200) -> None:
        self.payload = payload
        self.status_code = status
        self.text = ""

    def json(self):
        return self.payload


class FakeSession:
    RAW = (b"From: avery@example.invalid\r\nTo: jordan@example.invalid\r\nSubject: Invented note\r\n"
           b"Date: Sat, 01 Jan 2000 00:00:00 +0000\r\nMessage-ID: <1@example.invalid>\r\n\r\nHello.\r\n")

    def __init__(self, raw_payload=None) -> None:
        self.raw_payload = raw_payload

    def get(self, url, params, timeout):
        if url.endswith("/messages"):
            return FakeHTTP({"messages": [{"id": "m1", "threadId": "t1"}]})
        if self.raw_payload is not None:
            return FakeHTTP(self.raw_payload)
        return FakeHTTP({"id": "m1", "threadId": "t1", "internalDate": "946684800000",
                         "raw": base64.urlsafe_b64encode(self.RAW).decode()})


class GmailTests(_Base):
    PARAMS = {"selector": {"query": "subject:invented"}, "source_set": "sample-set",
              "archive": {"workspace": "sample-mail", "relative_path": "sample"}}

    def provider(self, session):
        return GmailProvider(
            client_factory=lambda: GmailApiClient(session),
            archive_factory=lambda **kw: GmailMessageArchive(roots={"sample-mail": self.root}, **kw))

    def test_preview_and_acquire(self):
        preview = self.run_provider(self.provider(FakeSession()), "preview_messages", dict(self.PARAMS))
        self.assertEqual(preview.metadata["matched_message_count"], 1)
        result = self.run_provider(self.provider(FakeSession()), "acquire_messages", dict(self.PARAMS))
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.metadata["created_message_count"], 1)
        [eml] = self.root.rglob("*.eml")
        self.assertEqual(eml.read_bytes(), FakeSession.RAW)

    def test_changed_message_response_fails_closed(self):
        provider = self.provider(FakeSession(raw_payload={"id": "m1", "payload": {}}))
        with self.assertRaisesRegex(ProviderError, "no raw content"):
            self.run_provider(provider, "acquire_messages", dict(self.PARAMS))
        self.assertEqual(list(self.root.rglob("*.eml")), [])

    def test_unbounded_selector_is_rejected(self):
        with self.assertRaisesRegex(ProviderError, "bounded"):
            self.run_provider(self.provider(FakeSession()), "preview_messages", {"selector": {}})


if __name__ == "__main__":
    unittest.main()
