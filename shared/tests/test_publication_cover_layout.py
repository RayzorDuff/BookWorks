"""Regression checks for publication cover placement and pagination."""
import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from PIL import Image

from shared.scripts.publication_cover import (
    prepend_docx_cover, prepend_html_cover, add_html_toc_logo,
)


class PublicationCoverTests(unittest.TestCase):
    def test_html_cover_without_toc_has_one_logo_only(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            image = root / "cover.png"
            Image.new("RGB", (100, 150), "white").save(image)
            html = root / "book.html"
            html.write_text("<html><head></head><body><h1>Chapter</h1></body></html>")
            prepend_html_cover(html, image)
            before = html.read_text()
            add_html_toc_logo(html, image)
            after = html.read_text()
            self.assertEqual(before, after)
            self.assertEqual(after.count('class="bookworks-cover"'), 1)
            self.assertNotIn('class="bookworks-toc-logo"', after)

    def test_html_logo_only_on_actual_toc(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            image = root / "logo.png"
            Image.new("RGB", (30, 30), "white").save(image)
            html = root / "book.html"
            html.write_text('<html><head></head><body><nav id="TOC"></nav><h1>Chapter</h1></body></html>')
            add_html_toc_logo(html, image)
            result = html.read_text()
            self.assertEqual(result.count('class="bookworks-toc-logo"'), 1)
            self.assertLess(result.index('class="bookworks-toc-logo"'), result.index('<nav id="TOC">'))

    def test_full_bleed_cover_does_not_add_break_run(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            image = root / "cover.png"
            Image.new("RGB", (200, 300), "white").save(image)
            target = root / "book.docx"
            doc = Document()
            sdt = OxmlElement("w:sdt")
            content = OxmlElement("w:sdtContent")
            p = OxmlElement("w:p")
            content.append(p)
            sdt.append(content)
            doc._body._body.insert(0, sdt)
            doc.save(target)
            prepend_docx_cover(target, image, full_bleed=True)
            rebuilt = Document(target)
            body = rebuilt._body._body
            first = next(x for x in body if x.tag == qn("w:p"))
            self.assertFalse(any(x.get(qn("w:type")) == "page" for x in first.iter(qn("w:br"))))
            toc = next(x for x in body if x.tag == qn("w:sdt"))
            self.assertTrue(any(x.get(qn("w:val")) == "1" for x in toc.iter(qn("w:pageBreakBefore"))))


if __name__ == "__main__":
    unittest.main()
