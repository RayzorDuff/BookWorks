from __future__ import annotations
import sys
import tempfile
import unittest
from pathlib import Path
from PIL import Image
from docx import Document
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"shared/scripts"))
from publication_cover import prepend_docx_cover
from canva_theme_ornaments import make_chapter_motif, decorate_docx, decorate_html

class CanvaThemeLayoutTests(unittest.TestCase):
    def test_full_page_cover_is_page_anchored(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            source=root/"art.png"
            Image.new("RGB",(800,1000),"#efe8cf").save(source)
            docx=root/"book.docx"
            d=Document();d.add_heading("Chapter One",level=1);d.save(docx)
            prepend_docx_cover(docx,source,full_bleed=True)
            with __import__("zipfile").ZipFile(docx) as z:
                xml=z.read("word/document.xml")
                self.assertIn(b"wp:anchor",xml)
                self.assertIn(b'relativeFrom="page"',xml)
                self.assertIn(b'behindDoc="1"',xml)

    def test_chapter_decorations_both_formats(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            cover=root/"cover.png"
            Image.new("RGB",(1000,1200),"#d0d6ce").save(cover)
            motif=make_chapter_motif(cover,root/"motif.png")
            docx=root/"book.docx"
            d=Document();d.add_heading("First",level=1);d.add_paragraph("Content");d.save(docx)
            self.assertEqual(decorate_docx(docx,motif),1)
            html=root/"book.html"
            html.write_text("<html><head></head><body><h1>First</h1><p>Body</p></body></html>")
            self.assertEqual(decorate_html(html,motif),1)
            self.assertIn("bookworks-chapter-motif",html.read_text())

if __name__=="__main__": unittest.main()
