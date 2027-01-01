"""Evidence, OCR and interpretation stay distinct for archive material (#11).

Uses one invented newspaper page. Nothing here contacts an archive.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image
import yaml

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "examples/evidence"
for entry in (ROOT, ROOT / "shared"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from providers import AcquisitionRequest, ProviderError  # noqa: E402
from providers.public_document import PublicDocumentProvider  # noqa: E402

PAGE, OCR = "source-example-newspaper-page", "source-example-newspaper-page-ocr"
EXTRACTION = Path("extraction/processed/extraction-example-newspaper-page.yml")


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def source_file(collection, record):
    return collection / "sources" / record["asset"]["uri"].split("example-sources/")[1]


class ExampleRecordTests(unittest.TestCase):
    def setUp(self):
        folder = EVIDENCE / "catalogs/source-documents"
        self.sources = {name: load(folder / f"{name}.yml") for name in (PAGE, OCR)}
        self.facts = {fact["id"]: fact for fact in load(EVIDENCE / EXTRACTION)["facts"]}

    def test_page_is_identified_dated_and_has_checked_rights(self):
        for record in self.sources.values():
            provenance = record["provenance"]
            identifiers = provenance["archive_identifiers"]
            self.assertEqual({"archive", "lccn", "issue_date", "edition", "page_sequence", "item_url"}, set(identifiers))
            self.assertEqual(identifiers["issue_date"], record["facts"]["publication_date"])
            self.assertEqual(identifiers["issue_date"], record["facts"]["document_date"])  # shown in source tables
            self.assertRegex(provenance["retrieved_at"], r"T.*[+]00:00$")
            self.assertTrue(provenance["rights"]["statement"] and provenance["rights"]["checked_on"])

    def test_ocr_names_its_engine_and_the_exact_image_it_read(self):
        page, ocr = self.sources[PAGE], self.sources[OCR]
        details = ocr["extraction"]["ocr"]
        self.assertTrue(details["engine"] and details["engine_version"] and details["produced_by"])
        self.assertEqual(details["derived_from_document_id"], PAGE)
        image = source_file(EVIDENCE, page)
        self.assertEqual(details["derived_from_sha256"], hashlib.sha256(image.read_bytes()).hexdigest())
        with Image.open(image) as picture:
            self.assertEqual(picture.format, "PNG")
        self.assertNotEqual(ocr["extraction"]["status"], "verified")

    def test_citations_point_at_the_page_and_quote_ocr_exactly(self):
        sequence = self.sources[PAGE]["provenance"]["archive_identifiers"]["page_sequence"]
        lines = source_file(EVIDENCE, self.sources[OCR]).read_text().splitlines()
        for fact in self.facts.values():
            for citation in fact["citations"]:
                self.assertIn(citation["source_document_id"], self.sources)
                self.assertEqual(citation["page"], sequence)
                if citation["source_document_id"] == OCR:
                    quoted = "\n".join(lines[citation["line_start"] - 1:citation["line_end"]])
                    self.assertEqual(citation["quoted_excerpt"], quoted)
                    self.assertEqual(citation["verification_status"], "unverified")

    def test_report_and_interpretation_are_separate_claims(self):
        report, conclusion = self.facts["gate-date-as-printed"], self.facts["season-start-interpretation"]
        self.assertEqual(report["assertion_type"], "factual_assertion")
        self.assertIn("date_observed", report)
        self.assertEqual(conclusion["assertion_type"], "editorial_interpretation")
        self.assertIn("date_inferred", conclusion)
        self.assertNotIn("date_observed", conclusion)
        self.assertFalse(any("quoted_excerpt" in citation for citation in conclusion["citations"]))
        self.assertFalse(conclusion["promoted_to_catalog"])


class ValidationTests(unittest.TestCase):
    """The engine's own validator, on copies with one thing wrong."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "evidence"
        shutil.copytree(EVIDENCE, self.root, ignore=shutil.ignore_patterns("build", "output", ".bookworks.local.yml"))
        (self.root / ".bookworks.local.yml").write_text(f'asset_roots:\n  example-sources: "{self.root / "sources"}"\n')

    def validate(self):
        return subprocess.run([sys.executable, str(ROOT / "shared/scripts/validate_catalogs.py")], cwd=self.root,
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def edit(self, path, change):
        data = load(self.root / path)
        change(data)
        (self.root / path).write_text(yaml.safe_dump(data))

    def test_example_is_valid(self):
        result = self.validate()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_altered_evidence_or_corrected_ocr_is_detected(self):
        for name in (PAGE, OCR):
            path = source_file(self.root, load(self.root / f"catalogs/source-documents/{name}.yml"))
            original = path.read_bytes()
            with self.subTest(name):
                path.write_bytes(original.replace(b"l5", b"15") if name == OCR else original + b"x")
                result = self.validate()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(path.name, result.stdout)
            path.write_bytes(original)

    def test_citations_must_resolve_and_claim_types_are_fixed(self):
        original = (self.root / EXTRACTION).read_text()
        for message, change in {
            "does not resolve": lambda d: d["facts"][0]["citations"][0].update(source_document_id="source-absent"),
            "line_end": lambda d: d["facts"][0]["citations"][1].update(line_start=4, line_end=3),
            "assertion_type": lambda d: d["facts"][1].update(assertion_type="true"),
            "citations": lambda d: d["facts"][1].update(citations=[]),
        }.items():
            with self.subTest(message):
                self.edit(EXTRACTION, change)
                result = self.validate()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stdout)
            (self.root / EXTRACTION).write_text(original)


class AcquisitionTests(unittest.TestCase):
    """What the existing public-document provider already guarantees for a page file."""

    URL = "https://newspapers.example/sn00000000/1901-04-05/ed-1/seq-3.png"

    def acquire(self, body, folder, kind="image/png"):
        class Response:
            status, headers = 200, {"Content-Type": kind}
            read = staticmethod(lambda: body)
            geturl = staticmethod(lambda: self.URL)

        request = AcquisitionRequest("acq-invented-page", "public-document", "download_document", {
            "url": self.URL, "allowed_hosts": ["newspapers.example"], "expected_content_types": ["image/png"]}, folder)
        return PublicDocumentProvider(lambda *_, **__: Response()).execute(request)

    def test_repeat_is_stable_and_a_changed_page_is_kept_beside_the_first(self):
        body = (EVIDENCE / "sources/newspapers/example-valley-ledger/1901-04-05/ed-1/page-3.png").read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            first, again = self.acquire(body, folder), self.acquire(body, folder)
            self.assertEqual(first.artifacts, again.artifacts)
            self.assertEqual(first.metadata["response_sha256"], hashlib.sha256(body).hexdigest())
            self.assertEqual(first.metadata["request_url"], self.URL)
            self.assertRegex(first.metadata["retrieved_at"], r"[+]00:00$")
            changed = self.acquire(body + b"rescanned", folder)
            self.assertNotEqual(changed.artifacts, first.artifacts)
            self.assertEqual(first.artifacts[0].read_bytes(), body)

    def test_an_error_page_is_not_stored_as_the_page(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ProviderError, "content type"):
                self.acquire(b"<html>Too many requests</html>", Path(directory), "text/html")
            self.assertEqual(list(Path(directory).rglob("*.*")), [])


if __name__ == "__main__":
    unittest.main()
