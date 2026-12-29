from pathlib import Path
import tempfile
import unittest

from docx import Document
from PIL import Image
from pypdf import PdfReader, PdfWriter
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared" / "scripts"))
from publication_cover import prepend_docx_cover, prepend_pdf_cover, prepend_html_cover


class CoverTests(unittest.TestCase):
    def test_cover_is_first_pdf_page(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            png = root / "cover.png"
            Image.new("RGB", (816, 1056), "white").save(png)
            pdf = root / "body.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=612, height=792)
            writer.add_blank_page(width=612, height=792)
            writer.write(str(pdf))
            prepend_pdf_cover(pdf, png)
            self.assertEqual(len(PdfReader(str(pdf)).pages), 3)

    def test_docx_cover_is_before_manuscript(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            png = root / "cover.png"
            Image.new("RGB", (816, 1056), "white").save(png)
            path = root / "body.docx"
            doc = Document()
            doc.add_paragraph("Table of Contents")
            doc.save(path)
            prepend_docx_cover(path, png)
            updated = Document(path)
            self.assertTrue(updated.sections[0].different_first_page_header_footer)
            self.assertIn("Table of Contents", [p.text for p in updated.paragraphs])

    def test_docx_missing_page_geometry_uses_letter_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            png = root / "cover.png"
            Image.new("RGB", (816, 1056), "white").save(png)
            path = root / "body.docx"
            doc = Document()
            doc.add_paragraph("Manuscript first paragraph")
            doc.save(path)
            # Pandoc can produce w:sectPr without w:pgSz or w:pgMar.
            from docx.oxml.ns import qn
            doc = Document(path)
            sect = doc.sections[0]._sectPr
            for tag in ("w:pgSz", "w:pgMar"):
                node = sect.find(qn(tag))
                if node is not None:
                    sect.remove(node)
            doc.save(path)
            prepend_docx_cover(path, png)
            updated = Document(path)
            self.assertTrue(updated.sections[0].different_first_page_header_footer)
            self.assertIn("Manuscript first paragraph", [p.text for p in updated.paragraphs])
            self.assertTrue(updated.inline_shapes)

    def test_html_cover_precedes_toc(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            png = root / "cover.png"
            Image.new("RGB", (816, 1056), "white").save(png)
            html = root / "body.html"
            html.write_text('<html><head></head><body><nav id="TOC">Contents</nav></body></html>')
            prepend_html_cover(html, png)
            text = html.read_text()
            self.assertLess(text.index('class="bookworks-cover"'), text.index('id="TOC"'))


if __name__ == "__main__":
    unittest.main()
