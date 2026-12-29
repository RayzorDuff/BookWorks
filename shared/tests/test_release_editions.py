"""Release-set verification and print layout helpers on synthetic content."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

import yaml
from PIL import Image
from pypdf import PdfReader, PdfWriter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from normalize_docx_tables import W, normalize_document_xml
from print_images import latex_manifest
from release_editions import verify

EDITION = dict(slug="sample-book", profile="draft", version="0.1.0", audience="private draft", review="Check")


class ReleaseEditionTests(unittest.TestCase):
    def test_short_rows_stay_together(self):
        rows = "".join(f"<w:tr><w:tc><w:t>{t}</w:t></w:tc></w:tr>"
                       for t in ("Title", "short", "long" * 400))
        xml = f'<w:tbl xmlns:w="{W[1:-1]}"><w:tblGrid><w:gridCol w:w="7000"/></w:tblGrid>{rows}</w:tbl>'
        result, _ = normalize_document_xml(xml.encode(), print_layout=True)
        root = ET.fromstring(result)
        self.assertEqual(len(list(root.iter(W + "tblHeader"))), 1)
        self.assertEqual(len(list(root.iter(W + "cantSplit"))), 2)

    def test_missing_or_tampered_pdf_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            pdf = Path(directory) / "test.pdf"
            receipt = Path(directory) / "receipt.yml"
            receipt.write_text("artifacts: [{format: pdf}]")
            with patch("release_editions.paths", return_value=(pdf, receipt)):
                with self.assertRaises(FileNotFoundError):
                    verify(EDITION)
                writer = PdfWriter()
                writer.add_blank_page(width=612, height=792)
                writer.write(pdf)
                receipt.write_text(yaml.safe_dump(dict(build_date="2000-01-01", artifacts=[
                    dict(format="pdf", filename=pdf.name, profile="manuscript-draft",
                         publication_version="0.7.0", size_bytes=pdf.stat().st_size,
                         sha256="incorrect", build_date="2000-01-01")])))
                with self.assertRaisesRegex(ValueError, "Receipt mismatch"):
                    verify(EDITION)

    def test_print_manifest_preserves_pixel_grid(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            image = folder / "map.png"
            Image.new("RGBA", (60, 40), "green").save(image)
            source = folder / "book.md"
            source.write_text(f"![Map]({image})")
            self.assertIn(".pdf)", latex_manifest(source).read_text())
            self.assertIn(".png)", source.read_text())
            pdf = PdfReader(next(folder.glob("*.pdf")))
            self.assertEqual(pdf.pages[0].images[0].image.size, (60, 40))
