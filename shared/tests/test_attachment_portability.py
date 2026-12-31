"""Synthetic offline regression tests for portable content-addressed attachment resolution (#1)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "shared" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from asset_workspaces import (  # noqa: E402
    AssetResolutionError,
    asset_uri,
    content_addressed_filename,
    preferred_extension_for_media_type,
    resolve_verified_asset,
)
from shared.providers.gmail_api import GmailRawMessage  # noqa: E402
from shared.providers.gmail_archive import GmailMessageArchive  # noqa: E402


SYNTHETIC_PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
SYNTHETIC_PDF_SHA = hashlib.sha256(SYNTHETIC_PDF).hexdigest()
SYNTHETIC_CSV = b"lot,turn\nA,1\n"
SYNTHETIC_CSV_SHA = hashlib.sha256(SYNTHETIC_CSV).hexdigest()


class AttachmentPortabilityResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.ws_a = self.base / "workspace-a"
        self.ws_b = self.base / "workspace-b"
        self.outside = self.base / "outside"
        for directory in (self.ws_a, self.ws_b, self.outside):
            directory.mkdir()
        self.roots = {"workspace-a": self.ws_a, "workspace-b": self.ws_b}

    def test_mime_based_filename_conventions_are_deterministic(self) -> None:
        self.assertEqual(
            preferred_extension_for_media_type("application/pdf"),
            ".pdf",
        )
        self.assertEqual(
            preferred_extension_for_media_type("application/pdf; charset=binary"),
            ".pdf",
        )
        self.assertEqual(
            preferred_extension_for_media_type("image/jpeg"),
            ".jpg",
        )
        self.assertEqual(
            preferred_extension_for_media_type("application/octet-stream"),
            ".blob",
        )
        self.assertEqual(
            preferred_extension_for_media_type(
                "application/octet-stream", original_filename="schedule.csv"
            ),
            ".csv",
        )
        self.assertEqual(
            preferred_extension_for_media_type(
                "application/octet-stream", original_filename="bad.tar.gz..!"
            ),
            ".blob",
        )
        self.assertEqual(
            content_addressed_filename(SYNTHETIC_PDF_SHA, media_type="application/pdf"),
            f"{SYNTHETIC_PDF_SHA}.pdf",
        )

    def test_extensionless_uri_resolves_extension_bearing_pdf_without_mutation(self) -> None:
        blobs = self.ws_a / "attachments" / "blobs"
        blobs.mkdir(parents=True)
        pdf_path = blobs / f"{SYNTHETIC_PDF_SHA}.pdf"
        pdf_path.write_bytes(SYNTHETIC_PDF)

        uri = asset_uri("workspace-a", f"attachments/blobs/{SYNTHETIC_PDF_SHA}")
        resolved = resolve_verified_asset(
            uri, self.roots, expected_sha256=SYNTHETIC_PDF_SHA, require_configured=True
        )
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved.match_kind, "extension_variant")
        self.assertEqual(resolved.resolved_path, pdf_path)
        self.assertEqual(resolved.sha256, SYNTHETIC_PDF_SHA)
        # Non-destructive: directory entries unchanged.
        self.assertEqual([p.name for p in blobs.iterdir()], [f"{SYNTHETIC_PDF_SHA}.pdf"])

    def test_extension_bearing_uri_resolves_extensionless_pdf_without_mutation(self) -> None:
        blobs = self.ws_a / "attachments" / "blobs"
        blobs.mkdir(parents=True)
        bare_path = blobs / SYNTHETIC_PDF_SHA
        bare_path.write_bytes(SYNTHETIC_PDF)

        for requested in (f"{SYNTHETIC_PDF_SHA}.pdf", f"{SYNTHETIC_PDF_SHA}.blob"):
            with self.subTest(requested=requested):
                uri = asset_uri("workspace-a", f"attachments/blobs/{requested}")
                resolved = resolve_verified_asset(
                    uri, self.roots, expected_sha256=SYNTHETIC_PDF_SHA, require_configured=True
                )
                assert resolved is not None
                self.assertEqual(resolved.match_kind, "extension_variant")
                self.assertEqual(resolved.resolved_path, bare_path)
                self.assertEqual(resolved.sha256, SYNTHETIC_PDF_SHA)
        self.assertEqual([p.name for p in blobs.iterdir()], [SYNTHETIC_PDF_SHA])

    def test_canonical_unicode_equivalents_resolve_in_both_directions(self) -> None:
        nfc_dir = unicodedata.normalize("NFC", "R\u00e9sum\u00e9s")
        nfd_dir = unicodedata.normalize("NFD", "R\u00e9sum\u00e9s")
        nfc_file = unicodedata.normalize("NFC", "Caf\u00e9-Notice.pdf")
        nfd_file = unicodedata.normalize("NFD", "Caf\u00e9-Notice.pdf")
        self.assertNotEqual(nfc_file, nfd_file)

        # Case 1: Write NFD directory & filename; request NFC.
        # On Linux ext4, macOS APFS, and macOS HFS+, NFD remains stored as NFD, so requesting
        # NFC differs from the stored directory entry and must classify as unicode_equivalent.
        docs_root = self.ws_a / "docs"
        target_dir = docs_root / nfd_dir
        target_dir.mkdir(parents=True)
        disk_file = target_dir / nfd_file
        disk_file.write_bytes(SYNTHETIC_PDF)
        [stored_dir] = list(docs_root.iterdir())
        [stored_file] = list(stored_dir.iterdir())

        uri_nfc = asset_uri("workspace-a", f"docs/{nfc_dir}/{nfc_file}")
        resolved = resolve_verified_asset(
            uri_nfc,
            self.roots,
            expected_sha256=SYNTHETIC_PDF_SHA,
            expected_size_bytes=len(SYNTHETIC_PDF),
            require_configured=True,
        )
        assert resolved is not None
        expected_kind_1 = (
            "exact"
            if (stored_dir.name == nfc_dir and stored_file.name == nfc_file)
            else "unicode_equivalent"
        )
        self.assertEqual(resolved.match_kind, expected_kind_1)
        self.assertEqual(resolved.resolved_path, stored_file)
        self.assertEqual(resolved.sha256, SYNTHETIC_PDF_SHA)
        self.assertEqual(resolved.sibling_variants, ())

        # Case 2: Write NFC filename; request NFD.
        # On normalization-preserving filesystems (Linux ext4, macOS APFS), stored name is NFC
        # while requested name is NFD -> unicode_equivalent. On filesystems that normalize stored
        # entries to NFD (macOS HFS+), stored name literally equals requested NFD -> exact.
        nfc_only_dir = self.ws_a / "other"
        nfc_only_dir.mkdir()
        (nfc_only_dir / nfc_file).write_bytes(SYNTHETIC_PDF)
        [stored_other] = list(nfc_only_dir.iterdir())
        uri_nfd = asset_uri("workspace-a", f"other/{nfd_file}")
        resolved_reverse = resolve_verified_asset(
            uri_nfd, self.roots, expected_sha256=SYNTHETIC_PDF_SHA, require_configured=True
        )
        assert resolved_reverse is not None
        expected_kind_2 = "exact" if stored_other.name == nfd_file else "unicode_equivalent"
        self.assertEqual(resolved_reverse.match_kind, expected_kind_2)
        self.assertEqual(resolved_reverse.resolved_path, stored_other)
        self.assertEqual(resolved_reverse.sibling_variants, ())

        # Case 3: Parent directory differs in Unicode normalization while leaf filename is ASCII.
        ascii_leaf = target_dir / "summary.pdf"
        ascii_leaf.write_bytes(SYNTHETIC_PDF)
        resolved_parent_only = resolve_verified_asset(
            asset_uri("workspace-a", f"docs/{nfc_dir}/summary.pdf"),
            self.roots,
            expected_sha256=SYNTHETIC_PDF_SHA,
            require_configured=True,
        )
        assert resolved_parent_only is not None
        expected_parent_kind = "exact" if stored_dir.name == nfc_dir else "unicode_equivalent"
        self.assertEqual(resolved_parent_only.match_kind, expected_parent_kind)
        self.assertEqual(resolved_parent_only.resolved_path.name, "summary.pdf")
        self.assertEqual(resolved_parent_only.sibling_variants, ())

    def test_normalization_insensitive_lookup_still_classifies_by_stored_entry_without_false_siblings(self) -> None:
        # Simulates macOS APFS where native os.path.lexists() returns True for NFC aliases of
        # NFD stored entries while directory enumeration returns the actual stored NFD spelling.
        nfd_dir = unicodedata.normalize("NFD", "R\u00e9sum\u00e9s")
        nfc_dir = unicodedata.normalize("NFC", "R\u00e9sum\u00e9s")
        nfd_file = unicodedata.normalize("NFD", "Caf\u00e9-APFS.pdf")
        nfc_file = unicodedata.normalize("NFC", "Caf\u00e9-APFS.pdf")

        target_dir = self.ws_a / nfd_dir
        target_dir.mkdir()
        disk_file = target_dir / nfd_file
        disk_file.write_bytes(SYNTHETIC_PDF)
        [stored_dir] = [p for p in self.ws_a.iterdir() if unicodedata.normalize("NFC", p.name) == nfc_dir]
        [stored_file] = list(stored_dir.iterdir())

        real_lexists = os.path.lexists

        def apfs_like_lexists(path: os.PathLike[str] | str) -> bool:
            p = Path(path)
            if real_lexists(p):
                return True
            if unicodedata.normalize("NFC", str(p)) == unicodedata.normalize("NFC", str(stored_file)):
                return True
            if unicodedata.normalize("NFC", str(p)) == unicodedata.normalize("NFC", str(stored_dir)):
                return True
            return False

        with patch("asset_workspaces.os.path.lexists", side_effect=apfs_like_lexists):
            resolved = resolve_verified_asset(
                asset_uri("workspace-a", f"{nfc_dir}/{nfc_file}"),
                self.roots,
                expected_sha256=SYNTHETIC_PDF_SHA,
                expected_size_bytes=len(SYNTHETIC_PDF),
                require_configured=True,
            )
        assert resolved is not None
        self.assertEqual(resolved.match_kind, "unicode_equivalent")
        self.assertEqual(resolved.resolved_path, stored_file)
        self.assertEqual(resolved.sibling_variants, ())

    def test_exact_spelling_priority_and_deterministic_unicode_ambiguity_on_all_filesystems(self) -> None:
        # Always verify exact-spelling priority and canonical-Unicode ambiguity rejection even on
        # filesystems (like macOS APFS/HFS+) that prevent creating two canonical equivalents on disk.
        nfc_name = unicodedata.normalize("NFC", "Caf\u00e9-Dual.pdf")
        nfd_name = unicodedata.normalize("NFD", "Caf\u00e9-Dual.pdf")
        dual_dir = self.ws_a / "dual"
        dual_dir.mkdir()
        (dual_dir / nfc_name).write_bytes(SYNTHETIC_PDF)

        # 1. Exact spelling takes priority when both NFC and NFD entries exist.
        real_iterdir = Path.iterdir

        def fake_dual_iterdir(path_self: Path):
            if path_self == dual_dir:
                return iter([dual_dir / nfc_name, dual_dir / nfd_name])
            return real_iterdir(path_self)

        with patch.object(Path, "iterdir", fake_dual_iterdir):
            exact_res = resolve_verified_asset(
                asset_uri("workspace-a", f"dual/{nfc_name}"),
                self.roots,
                expected_sha256=SYNTHETIC_PDF_SHA,
                require_configured=True,
            )
        assert exact_res is not None
        self.assertEqual(exact_res.match_kind, "exact")
        self.assertEqual(exact_res.resolved_path.name, nfc_name)

        # 2. Requesting a non-exact canonical equivalent when two canonical equivalents exist -> ambiguous_match.
        form_a = "\u1eb9\u0301.pdf"
        form_b = "e\u0323\u0301.pdf"
        form_c = "\u00e9\u0323.pdf"

        def fake_ambiguous_iterdir(path_self: Path):
            if path_self == dual_dir:
                return iter([dual_dir / form_a, dual_dir / form_b])
            return real_iterdir(path_self)

        with patch.object(Path, "iterdir", fake_ambiguous_iterdir):
            with self.assertRaises(AssetResolutionError) as ctx:
                resolve_verified_asset(
                    asset_uri("workspace-a", f"dual/{form_c}"),
                    self.roots,
                    expected_sha256=SYNTHETIC_PDF_SHA,
                    require_configured=True,
                )
        self.assertEqual(ctx.exception.reason, "ambiguous_match")
        self.assertEqual(len(ctx.exception.candidates), 2)

    def test_incorrect_content_hashes_are_rejected(self) -> None:
        blobs = self.ws_a / "attachments" / "blobs"
        blobs.mkdir(parents=True)
        corrupt_variant = blobs / f"{SYNTHETIC_PDF_SHA}.pdf"
        corrupt_variant.write_bytes(b"tampered bytes")

        # Variant lookup rejects wrong bytes.
        uri_bare = asset_uri("workspace-a", f"attachments/blobs/{SYNTHETIC_PDF_SHA}")
        with self.assertRaises(AssetResolutionError) as ctx:
            resolve_verified_asset(uri_bare, self.roots, expected_sha256=SYNTHETIC_PDF_SHA)
        self.assertEqual(ctx.exception.reason, "hash_mismatch")

        # Exact lookup rejects wrong bytes even without explicit expected_sha256
        # because the filename itself is SHA-256-addressed.
        uri_pdf = asset_uri("workspace-a", f"attachments/blobs/{SYNTHETIC_PDF_SHA}.pdf")
        with self.assertRaises(AssetResolutionError) as ctx2:
            resolve_verified_asset(uri_pdf, self.roots)
        self.assertEqual(ctx2.exception.reason, "hash_mismatch")

        # Canonical Unicode lookup also rejects wrong hash.
        nfd_name = unicodedata.normalize("NFD", "Caf\u00e9.pdf")
        nfc_name = unicodedata.normalize("NFC", "Caf\u00e9.pdf")
        (self.ws_a / nfd_name).write_bytes(b"wrong bytes")
        with self.assertRaises(AssetResolutionError) as ctx3:
            resolve_verified_asset(
                asset_uri("workspace-a", nfc_name),
                self.roots,
                expected_sha256=SYNTHETIC_PDF_SHA,
            )
        self.assertEqual(ctx3.exception.reason, "hash_mismatch")

    def test_ambiguous_extension_and_unicode_candidates_are_rejected(self) -> None:
        blobs = self.ws_a / "attachments" / "blobs"
        blobs.mkdir(parents=True)
        (blobs / f"{SYNTHETIC_PDF_SHA}.pdf").write_bytes(SYNTHETIC_PDF)
        (blobs / f"{SYNTHETIC_PDF_SHA}.blob").write_bytes(SYNTHETIC_PDF)

        uri_bare = asset_uri("workspace-a", f"attachments/blobs/{SYNTHETIC_PDF_SHA}")
        with self.assertRaises(AssetResolutionError) as ctx:
            resolve_verified_asset(uri_bare, self.roots, expected_sha256=SYNTHETIC_PDF_SHA)
        self.assertEqual(ctx.exception.reason, "ambiguous_match")
        self.assertEqual(len(ctx.exception.candidates), 2)

        # Two canonically equivalent combining-mark spellings on disk, third spelling requested.
        # On normalization-sensitive filesystems (e.g. Linux ext4) both files coexist on disk;
        # deterministic mocked coverage in test_exact_spelling_priority_and_deterministic_unicode_ambiguity_on_all_filesystems
        # covers normalization-insensitive filesystems as well.
        unicode_dir = self.ws_a / "unicode"
        unicode_dir.mkdir()
        form_a = "\u1eb9\u0301.pdf"  # LATIN SMALL LETTER E WITH DOT BELOW + COMBINING ACUTE
        form_b = "e\u0323\u0301.pdf"  # NFD
        form_c = "\u00e9\u0323.pdf"  # LATIN SMALL LETTER E WITH ACUTE + COMBINING DOT BELOW
        self.assertEqual(unicodedata.normalize("NFC", form_a), unicodedata.normalize("NFC", form_b))
        self.assertEqual(unicodedata.normalize("NFC", form_a), unicodedata.normalize("NFC", form_c))
        try:
            (unicode_dir / form_a).write_bytes(SYNTHETIC_PDF)
            (unicode_dir / form_b).write_bytes(SYNTHETIC_PDF)
        except OSError:
            pass
        if len(list(unicode_dir.iterdir())) >= 2:
            with self.assertRaises(AssetResolutionError) as ctx2:
                resolve_verified_asset(
                    asset_uri("workspace-a", f"unicode/{form_c}"),
                    self.roots,
                    expected_sha256=SYNTHETIC_PDF_SHA,
                )
            self.assertEqual(ctx2.exception.reason, "ambiguous_match")
            self.assertEqual(len(ctx2.exception.candidates), 2)

    def test_no_cross_workspace_fallback(self) -> None:
        other_blobs = self.ws_b / "attachments" / "blobs"
        other_blobs.mkdir(parents=True)
        (other_blobs / f"{SYNTHETIC_PDF_SHA}.pdf").write_bytes(SYNTHETIC_PDF)

        uri = asset_uri("workspace-a", f"attachments/blobs/{SYNTHETIC_PDF_SHA}")
        with self.assertRaises(AssetResolutionError) as ctx:
            resolve_verified_asset(uri, self.roots, expected_sha256=SYNTHETIC_PDF_SHA)
        self.assertEqual(ctx.exception.reason, "missing")

    def test_symlink_escape_rejected_for_exact_unicode_and_extension_variants(self) -> None:
        secret = self.outside / "outside.pdf"
        secret.write_bytes(SYNTHETIC_PDF)

        blobs = self.ws_a / "attachments" / "blobs"
        blobs.mkdir(parents=True)
        escaped_variant = blobs / f"{SYNTHETIC_PDF_SHA}.pdf"
        try:
            escaped_variant.symlink_to(secret)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")

        # Exact symlink escape
        with self.assertRaises(AssetResolutionError) as ctx_exact:
            resolve_verified_asset(
                asset_uri("workspace-a", f"attachments/blobs/{SYNTHETIC_PDF_SHA}.pdf"),
                self.roots,
                expected_sha256=SYNTHETIC_PDF_SHA,
            )
        self.assertEqual(ctx_exact.exception.reason, "unsafe_path")

        # Extension-variant symlink escape
        with self.assertRaises(AssetResolutionError) as ctx_variant:
            resolve_verified_asset(
                asset_uri("workspace-a", f"attachments/blobs/{SYNTHETIC_PDF_SHA}"),
                self.roots,
                expected_sha256=SYNTHETIC_PDF_SHA,
            )
        self.assertEqual(ctx_variant.exception.reason, "unsafe_path")

        # Unicode-equivalent symlink escape
        nfd_link = self.ws_a / unicodedata.normalize("NFD", "Caf\u00e9-Link.pdf")
        nfd_link.symlink_to(secret)
        with self.assertRaises(AssetResolutionError) as ctx_unicode:
            resolve_verified_asset(
                asset_uri("workspace-a", unicodedata.normalize("NFC", "Caf\u00e9-Link.pdf")),
                self.roots,
                expected_sha256=SYNTHETIC_PDF_SHA,
            )
        self.assertEqual(ctx_unicode.exception.reason, "unsafe_path")

    def test_fallback_resolution_preserves_exact_bytes_and_enforces_declared_size_and_hash(self) -> None:
        blobs = self.ws_a / "attachments" / "blobs"
        blobs.mkdir(parents=True)
        pdf_variant = blobs / f"{SYNTHETIC_PDF_SHA}.pdf"
        pdf_variant.write_bytes(SYNTHETIC_PDF)

        # Extension-variant fallback returns exact bytes without modifying disk.
        uri_bare = asset_uri("workspace-a", f"attachments/blobs/{SYNTHETIC_PDF_SHA}")
        resolved = resolve_verified_asset(
            uri_bare,
            self.roots,
            expected_sha256=SYNTHETIC_PDF_SHA,
            expected_size_bytes=len(SYNTHETIC_PDF),
            require_configured=True,
        )
        assert resolved is not None
        self.assertEqual(resolved.resolved_path.read_bytes(), SYNTHETIC_PDF)
        self.assertEqual(resolved.size_bytes, len(SYNTHETIC_PDF))

        # Extension-variant fallback MUST NOT bypass declared size_bytes check.
        with self.assertRaises(AssetResolutionError) as ctx_size:
            resolve_verified_asset(
                uri_bare,
                self.roots,
                expected_sha256=SYNTHETIC_PDF_SHA,
                expected_size_bytes=len(SYNTHETIC_PDF) + 1,
                require_configured=True,
            )
        self.assertEqual(ctx_size.exception.reason, "size_mismatch")

        # Extension-variant fallback MUST NOT bypass declared sha256 check.
        with self.assertRaises(AssetResolutionError) as ctx_hash:
            resolve_verified_asset(
                uri_bare,
                self.roots,
                expected_sha256=SYNTHETIC_CSV_SHA,
                require_configured=True,
            )
        self.assertEqual(ctx_hash.exception.reason, "hash_mismatch")

        # Unicode-equivalent fallback MUST NOT bypass declared size_bytes or sha256 checks.
        nfd_file = self.ws_a / unicodedata.normalize("NFD", "Caf\u00e9-Check.pdf")
        nfd_file.write_bytes(SYNTHETIC_PDF)
        uri_nfc = asset_uri("workspace-a", unicodedata.normalize("NFC", "Caf\u00e9-Check.pdf"))
        resolved_u = resolve_verified_asset(
            uri_nfc,
            self.roots,
            expected_sha256=SYNTHETIC_PDF_SHA,
            expected_size_bytes=len(SYNTHETIC_PDF),
            require_configured=True,
        )
        assert resolved_u is not None
        self.assertEqual(resolved_u.resolved_path.read_bytes(), SYNTHETIC_PDF)
        with self.assertRaises(AssetResolutionError) as ctx_u_size:
            resolve_verified_asset(
                uri_nfc,
                self.roots,
                expected_sha256=SYNTHETIC_PDF_SHA,
                expected_size_bytes=len(SYNTHETIC_PDF) + 5,
                require_configured=True,
            )
        self.assertEqual(ctx_u_size.exception.reason, "size_mismatch")


class AttachmentAuditAndGmailCompatibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.ws = self.base / "archive-ws"
        self.ws.mkdir()
        self.collection = self.base / "collection"
        (self.collection / "catalogs" / "source-documents").mkdir(parents=True)
        (self.collection / "bookworks.yml").write_text("id: synthetic-audit\n", encoding="utf-8")
        (self.collection / ".bookworks.local.yml").write_text(
            yaml.safe_dump({"asset_roots": {"archive-ws": str(self.ws)}}),
            encoding="utf-8",
        )

    def test_gmail_extract_uses_mime_extension_and_reuses_legacy_extensionless_variants(self) -> None:
        raw = (
            b"Message-ID: <m1@example.invalid>\r\n"
            b"MIME-Version: 1.0\r\n"
            b"Content-Type: multipart/mixed; boundary=bnd\r\n\r\n"
            b"--bnd\r\nContent-Type: text/plain\r\n\r\nSynthetic body\r\n"
            b"--bnd\r\nContent-Type: application/pdf\r\n"
            b"Content-Disposition: attachment; filename=notice.pdf\r\n"
            b"Content-Transfer-Encoding: base64\r\n\r\n"
            + b"JVBERi0xLjQKMSAwIG9iago8PCAvVHlwZSAvQ2F0YWxvZyA+PgplbmRvYmoKJSVFT0YK\r\n"
            b"--bnd--\r\n"
        )
        roots = {"archive-ws": self.ws}
        archive = GmailMessageArchive(
            workspace="archive-ws",
            relative_path="email/synthetic",
            source_set="synthetic",
            roots=roots,
        )
        archive.archive_raw_message(
            GmailRawMessage(
                message_id="m1",
                thread_id="t1",
                label_ids=("INBOX",),
                history_id="1",
                internal_date="1700000000000",
                size_estimate=len(raw),
                raw_bytes=raw,
            )
        )
        result = archive.extract_attachments()
        self.assertEqual(result["unique_attachment_count"], 1)
        manifest_path = self.ws / "email/synthetic/manifests/attachments.yml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        blob_uri = manifest["attachments"][0]["blob_uri"]
        self.assertTrue(blob_uri.endswith(f"{SYNTHETIC_PDF_SHA}.pdf"), blob_uri)

        # Simulate a legacy manifest pointing at the extensionless SHA-256 URI
        # while the file on disk has .pdf (e.g. macOS cloud-drive extension rewrite).
        legacy_uri = asset_uri("archive-ws", f"email/synthetic/attachments/blobs/{SYNTHETIC_PDF_SHA}")
        manifest["attachments"][0]["blob_uri"] = legacy_uri
        manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
        meta_path = self.ws / "email/synthetic/metadata/m1.yml"
        meta = yaml.safe_load(meta_path.read_text(encoding="utf-8"))
        meta["attachments"][0]["blob_uri"] = legacy_uri
        meta_path.write_text(yaml.safe_dump(meta, sort_keys=False), encoding="utf-8")

        # Reconciliation must verify cleanly via extension-variant resolution
        # without triggering derivative recovery or renaming the archive.
        reconcile = archive.reconcile_attachments(self.collection / "catalogs" / "source-documents")
        self.assertFalse(reconcile["derivative_recovery_triggered"])
        self.assertEqual(reconcile["stale_derivative_reference_count"], 0)
        self.assertEqual(reconcile["unique_attachment_count"], 1)
        self.assertEqual(
            yaml.safe_load(manifest_path.read_text(encoding="utf-8"))["attachments"][0]["blob_uri"],
            legacy_uri,
        )

    def test_readonly_integrity_audit_reports_variants_and_errors_without_modifying_files(self) -> None:
        blobs = self.ws / "attachments" / "blobs"
        blobs.mkdir(parents=True)
        (blobs / f"{SYNTHETIC_PDF_SHA}.pdf").write_bytes(SYNTHETIC_PDF)

        nfd_name = unicodedata.normalize("NFD", "Caf\u00e9-Schedule.csv")
        nfc_name = unicodedata.normalize("NFC", "Caf\u00e9-Schedule.csv")
        (self.ws / nfd_name).write_bytes(SYNTHETIC_CSV)
        [stored_csv] = [p for p in self.ws.iterdir() if p.is_file()]
        requested_csv_name = nfc_name if stored_csv.name != nfc_name else nfd_name

        catalog = self.collection / "catalogs" / "source-documents"
        (catalog / "doc-extension-variant.yml").write_text(
            yaml.safe_dump(
                {
                    "id": "doc-extension-variant",
                    "record_type": "source_document",
                    "asset": {
                        "uri": asset_uri("archive-ws", f"attachments/blobs/{SYNTHETIC_PDF_SHA}"),
                        "sha256": SYNTHETIC_PDF_SHA,
                        "size_bytes": len(SYNTHETIC_PDF),
                    },
                }
            ),
            encoding="utf-8",
        )
        (catalog / "doc-unicode.yml").write_text(
            yaml.safe_dump(
                {
                    "id": "doc-unicode",
                    "record_type": "source_document",
                    "asset": {
                        "uri": asset_uri("archive-ws", requested_csv_name),
                        "sha256": SYNTHETIC_CSV_SHA,
                        "size_bytes": len(SYNTHETIC_CSV),
                    },
                }
            ),
            encoding="utf-8",
        )

        manifest_path = self.base / "attachments.yml"
        manifest_before = yaml.safe_dump(
            {
                "record_type": "gmail_attachment_manifest",
                "attachments": [
                    {
                        "sha256": SYNTHETIC_PDF_SHA,
                        "blob_uri": asset_uri("archive-ws", f"attachments/blobs/{SYNTHETIC_PDF_SHA}"),
                        "size_bytes": len(SYNTHETIC_PDF),
                    }
                ],
            }
        )
        manifest_path.write_text(manifest_before, encoding="utf-8")

        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "validate_assets.py"),
                "--audit",
                "--json",
                "--catalog-root",
                str(catalog),
                "--config",
                str(self.collection / ".bookworks.local.yml"),
                "--attachment-manifest",
                str(manifest_path),
            ],
            cwd=self.collection,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["read_only"])
        self.assertEqual(report["summary"]["total"], 3)
        self.assertEqual(report["summary"]["verified"], 3)
        self.assertEqual(report["summary"]["extension_variant"], 2)
        self.assertEqual(report["summary"]["unicode_equivalent"], 1)
        self.assertEqual(report["summary"]["exact"], 0)
        self.assertEqual(report["summary"]["errors"], 0)
        # No entry should report a false self-alias sibling warning.
        for entry in report["entries"]:
            for warning in entry.get("warnings") or []:
                self.assertNotIn("coexisting sibling variant", warning)
        # Confirm strictly read-only: manifest and workspace unchanged.
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), manifest_before)
        self.assertEqual([p.name for p in blobs.iterdir()], [f"{SYNTHETIC_PDF_SHA}.pdf"])

        # Add a bad-hash catalog entry and confirm audit fails with actionable diagnostics.
        (catalog / "doc-bad-hash.yml").write_text(
            yaml.safe_dump(
                {
                    "id": "doc-bad-hash",
                    "record_type": "source_document",
                    "asset": {
                        "uri": asset_uri("archive-ws", requested_csv_name),
                        "sha256": "0" * 64,
                    },
                }
            ),
            encoding="utf-8",
        )
        proc_fail = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "validate_assets.py"),
                "--audit",
                "--json",
                "--catalog-root",
                str(catalog),
                "--config",
                str(self.collection / ".bookworks.local.yml"),
            ],
            cwd=self.collection,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_fail.returncode, 1)
        fail_report = json.loads(proc_fail.stdout)
        self.assertEqual(fail_report["summary"]["errors"], 1)
        self.assertEqual(fail_report["error_reasons"].get("hash_mismatch"), 1)


if __name__ == "__main__":
    unittest.main()
