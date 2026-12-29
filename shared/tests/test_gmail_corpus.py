from __future__ import annotations

from pathlib import Path
import hashlib
import tempfile
import unittest
import yaml

from shared.providers.base import ProviderError
from shared.providers.gmail_api import GmailRawMessage, GmailSelection
from shared.providers.gmail_archive import GmailMessageArchive
from shared.providers.gmail_corpus import GmailCorpusCoordinator
from shared.scripts.asset_workspaces import resolve_asset_uri


class FakeCorpusClient:
    def __init__(self):
        self.raw_calls: list[str] = []

    def select_messages(self, selector, *, include_spam_trash=False, thread_mode="matched_messages_only"):
        query = selector.get("query")
        if query == "family":
            rows = (("m1", "t1"), ("m2", "t2"))
        elif query == "hoa":
            rows = (("m2", "t2"), ("m3", "t3"))
        else:
            rows = ()
        return GmailSelection(messages=rows, list_pages=1, selector_sources=("query",))

    def get_raw_message(self, message_id):
        self.raw_calls.append(message_id)
        body = f"Subject: {message_id}\r\n\r\nbody\r\n".encode()
        return GmailRawMessage(
            message_id=message_id,
            thread_id=f"t{message_id[1:]}",
            label_ids=("INBOX",),
            history_id="100",
            internal_date="1700000000000",
            size_estimate=len(body),
            raw_bytes=body,
        )


class GmailCorpusCoordinatorTests(unittest.TestCase):
    def _fixtures(self, shared_root: Path, local_root: Path):
        corpus = {
            "id": "property-correspondence",
            "status": "active",
            "acquisition_approval": {
                "status": "approved",
                "approved_at": "2026-08-24",
                "basis": ["test preview"],
            },
            "publication_ids": ["atlas-a", "atlas-b"],
            "email_source_ids": ["family", "hoa"],
            "archive": {"workspace": "property-shared", "relative_path": "email/property-correspondence"},
        }
        definitions = {
            "family": {
                "id": "family", "source_set": "family", "status": "active",
                "project_ids": ["atlas-a"], "selector": {"query": "family"},
                "thread_mode": "complete_matched_threads", "include_spam_trash": False,
                "archive": {"workspace": "property-shared", "relative_path": "email/family"},
            },
            "hoa": {
                "id": "hoa", "source_set": "hoa", "status": "active",
                "project_ids": ["atlas-b"], "selector": {"query": "hoa"},
                "thread_mode": "matched_messages_only", "include_spam_trash": False,
                "archive": {"workspace": "example-property", "relative_path": "email/hoa"},
            },
        }
        roots = {"property-shared": shared_root, "example-property": local_root}
        return corpus, definitions, roots

    @staticmethod
    def _message(message_id: str) -> GmailRawMessage:
        body = f"Subject: {message_id}\r\n\r\nexisting\r\n".encode()
        return GmailRawMessage(
            message_id=message_id,
            thread_id=f"t{message_id[1:]}",
            label_ids=("INBOX",),
            history_id="50",
            internal_date="1600000000000",
            size_estimate=len(body),
            raw_bytes=body,
        )

    def test_preview_reports_existing_archive_reuse_and_fetch_requirement(self):
        with tempfile.TemporaryDirectory() as shared_tmp, tempfile.TemporaryDirectory() as local_tmp:
            shared_root, local_root = Path(shared_tmp), Path(local_tmp)
            corpus, definitions, roots = self._fixtures(shared_root, local_root)
            hoa = GmailMessageArchive(
                workspace="example-property", relative_path="email/hoa", source_set="hoa",
                project_ids=["atlas-b"], roots=roots,
            )
            hoa.archive_raw_message(self._message("m2"))
            hoa.archive_raw_message(self._message("m3"))
            client = FakeCorpusClient()
            preview = GmailCorpusCoordinator(client_factory=lambda: client, roots=roots).preview(
                corpus, definitions=definitions
            )
            self.assertEqual(preview["union_message_count"], 3)
            self.assertEqual(preview["overlapping_message_count"], 1)
            self.assertEqual(preview["reusable_existing_member_archive_message_count"], 2)
            self.assertEqual(preview["gmail_raw_fetch_required_count"], 1)
            self.assertEqual(client.raw_calls, [])

    def test_acquire_fetches_only_missing_and_adopts_existing_raw_uri_without_copy(self):
        with tempfile.TemporaryDirectory() as shared_tmp, tempfile.TemporaryDirectory() as local_tmp:
            shared_root, local_root = Path(shared_tmp), Path(local_tmp)
            corpus, definitions, roots = self._fixtures(shared_root, local_root)
            hoa = GmailMessageArchive(
                workspace="example-property", relative_path="email/hoa", source_set="hoa",
                project_ids=["atlas-b"], roots=roots,
            )
            hoa.archive_raw_message(self._message("m2"))
            hoa.archive_raw_message(self._message("m3"))
            client = FakeCorpusClient()
            result = GmailCorpusCoordinator(client_factory=lambda: client, roots=roots).acquire(
                corpus, definitions=definitions, extract_attachments=False
            )
            self.assertEqual(result["gmail_raw_message_fetch_count"], 1)
            self.assertEqual(result["adopted_existing_raw_message_count"], 2)
            self.assertEqual(client.raw_calls, ["m1"])
            self.assertTrue((shared_root / "email/property-correspondence/messages/m1.eml").is_file())
            self.assertFalse((shared_root / "email/property-correspondence/messages/m2.eml").exists())
            meta2 = yaml.safe_load(
                (shared_root / "email/property-correspondence/metadata/m2.yml").read_text()
            )
            self.assertEqual(meta2["canonical_adoption"]["origin_source_set"], "hoa")
            self.assertFalse(meta2["canonical_adoption"]["raw_message_copied"])
            self.assertIn("bwasset://example-property/email/hoa/messages/m2.eml", meta2["raw_message"]["uri"])
            self.assertEqual(
                [item["email_source_id"] for item in meta2["source_memberships"]],
                ["family", "hoa"],
            )
            manifest = yaml.safe_load(
                (shared_root / "email/property-correspondence/manifests/messages.yml").read_text()
            )
            by_id = {row["gmail_message_id"]: row for row in manifest["messages"]}
            self.assertEqual(
                [item["email_source_id"] for item in by_id["m2"]["source_memberships"]],
                ["family", "hoa"],
            )

    def test_acquire_fails_closed_without_approved_active_corpus(self):
        with tempfile.TemporaryDirectory() as shared_tmp, tempfile.TemporaryDirectory() as local_tmp:
            shared_root, local_root = Path(shared_tmp), Path(local_tmp)
            corpus, definitions, roots = self._fixtures(shared_root, local_root)
            corpus["status"] = "draft"
            client = FakeCorpusClient()
            with self.assertRaisesRegex(ProviderError, "not active"):
                GmailCorpusCoordinator(client_factory=lambda: client, roots=roots).acquire(
                    corpus, definitions=definitions, extract_attachments=False
                )
            self.assertEqual(client.raw_calls, [])

    def test_acquire_fails_closed_when_member_source_is_not_active(self):
        with tempfile.TemporaryDirectory() as shared_tmp, tempfile.TemporaryDirectory() as local_tmp:
            shared_root, local_root = Path(shared_tmp), Path(local_tmp)
            corpus, definitions, roots = self._fixtures(shared_root, local_root)
            definitions["family"]["status"] = "draft"
            client = FakeCorpusClient()
            with self.assertRaisesRegex(ProviderError, "non-active member"):
                GmailCorpusCoordinator(client_factory=lambda: client, roots=roots).acquire(
                    corpus, definitions=definitions, extract_attachments=False
                )
            self.assertEqual(client.raw_calls, [])

    def test_adopted_completed_attachments_reuse_existing_blob_uri(self):
        with tempfile.TemporaryDirectory() as shared_tmp, tempfile.TemporaryDirectory() as local_tmp:
            shared_root, local_root = Path(shared_tmp), Path(local_tmp)
            roots = {"property-shared": shared_root, "example-property": local_root}
            raw = (
                b"Message-ID: <m2@example.com>\r\n"
                b"MIME-Version: 1.0\r\n"
                b"Content-Type: multipart/mixed; boundary=x\r\n\r\n"
                b"--x\r\nContent-Type: text/plain\r\n\r\nbody\r\n"
                b"--x\r\nContent-Type: application/pdf\r\n"
                b"Content-Disposition: attachment; filename=test.pdf\r\n"
                b"Content-Transfer-Encoding: base64\r\n\r\nUERG\r\n"
                b"--x--\r\n"
            )
            origin = GmailMessageArchive(
                workspace="example-property", relative_path="email/hoa", source_set="hoa",
                project_ids=["atlas-b"], roots=roots,
            )
            origin.archive_raw_message(GmailRawMessage(
                message_id="m2", thread_id="t2", label_ids=("INBOX",), history_id="1",
                internal_date="1", size_estimate=len(raw), raw_bytes=raw,
            ))
            origin.extract_attachments()
            origin_record = origin.archived_message_records()["m2"]
            origin_blob_uri = origin_record["attachments"][0]["blob_uri"]

            canonical = GmailMessageArchive(
                workspace="property-shared", relative_path="email/property-correspondence",
                source_set="property-correspondence", project_ids=["atlas-a", "atlas-b"], roots=roots,
            )
            canonical.adopt_archived_message(
                origin_record, origin_source_set="hoa", origin_metadata_uri=origin.metadata_uri_for("m2")
            )
            result = canonical.extract_attachments()
            manifest = yaml.safe_load(
                (shared_root / "email/property-correspondence/manifests/attachments.yml").read_text()
            )
            self.assertEqual(result["unique_attachment_count"], 1)
            self.assertEqual(manifest["attachments"][0]["blob_uri"], origin_blob_uri)
            self.assertFalse((shared_root / "email/property-correspondence/attachments/blobs").exists())


    def test_adopted_invalid_attachment_blob_is_rebuilt_from_verified_raw_message(self):
        with tempfile.TemporaryDirectory() as shared_tmp, tempfile.TemporaryDirectory() as local_tmp:
            shared_root, local_root = Path(shared_tmp), Path(local_tmp)
            roots = {"property-shared": shared_root, "example-property": local_root}
            raw = (
                b"Message-ID: <m2@example.com>\r\n"
                b"MIME-Version: 1.0\r\n"
                b"Content-Type: multipart/mixed; boundary=x\r\n\r\n"
                b"--x\r\nContent-Type: text/plain\r\n\r\nbody\r\n"
                b"--x\r\nContent-Type: application/pdf\r\n"
                b"Content-Disposition: attachment; filename=test.pdf\r\n"
                b"Content-Transfer-Encoding: base64\r\n\r\nUERG\r\n"
                b"--x--\r\n"
            )
            origin = GmailMessageArchive(
                workspace="example-property", relative_path="email/hoa", source_set="hoa",
                project_ids=["atlas-b"], roots=roots,
            )
            origin.archive_raw_message(GmailRawMessage(
                message_id="m2", thread_id="t2", label_ids=("INBOX",), history_id="1",
                internal_date="1", size_estimate=len(raw), raw_bytes=raw,
            ))
            origin.extract_attachments()
            origin_record = origin.archived_message_records()["m2"]
            origin_blob_uri = origin_record["attachments"][0]["blob_uri"]
            origin_blob_path = resolve_asset_uri(origin_blob_uri, roots)
            self.assertIsNotNone(origin_blob_path)
            origin_blob_path.write_bytes(b"corrupt derivative")

            canonical = GmailMessageArchive(
                workspace="property-shared", relative_path="email/property-correspondence",
                source_set="property-correspondence", project_ids=["atlas-a", "atlas-b"], roots=roots,
            )
            canonical.adopt_archived_message(
                origin_record, origin_source_set="hoa", origin_metadata_uri=origin.metadata_uri_for("m2")
            )
            result = canonical.extract_attachments()
            canonical_record = canonical.archived_message_records()["m2"]
            rebuilt = canonical_record["attachments"][0]
            rebuilt_path = resolve_asset_uri(rebuilt["blob_uri"], roots)

            self.assertEqual(result["recovered_attachment_derivative_message_count"], 1)
            self.assertEqual(result["recovered_attachment_derivative_message_ids"], ["m2"])
            self.assertEqual(result["invalid_existing_attachment_blob_reference_count"], 1)
            self.assertEqual(result["repaired_canonical_attachment_blob_count"], 0)
            self.assertNotEqual(rebuilt["blob_uri"], origin_blob_uri)
            self.assertTrue(str(rebuilt["blob_uri"]).startswith("bwasset://property-shared/"))
            self.assertIsNotNone(rebuilt_path)
            self.assertEqual(hashlib.sha256(rebuilt_path.read_bytes()).hexdigest(), rebuilt["sha256"])
            self.assertEqual(origin_blob_path.read_bytes(), b"corrupt derivative")
            self.assertEqual(
                canonical_record["attachment_derivative_recovery"]["status"],
                "rebuilt_from_verified_raw_message",
            )
            self.assertEqual(
                canonical_record["attachment_derivative_recovery"]["invalid_references"][0]["reason"],
                "blob_hash_mismatch",
            )



if __name__ == "__main__":
    unittest.main()
