from __future__ import annotations
import sys
import tempfile
import unittest
from pathlib import Path
from PIL import Image
from docx import Document

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"shared/scripts"))
from chapter_art import slugify, chapter_images, chapter_layout, decorate_docx_chapters, decorate_html_chapters

class ChapterArtTests(unittest.TestCase):
    def test_named_matching_across_formats(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            folder=root/"assets/images/chapter-art"
            folder.mkdir(parents=True)
            art=folder/"the-four-movements.png"
            Image.new("RGB",(600,200),"#b6c1ab").save(art)
            images=chapter_images(root)
            self.assertEqual(slugify("3  The Four Movements"),"the-four-movements")
            self.assertEqual(len(images),1)
            word=root/"test.docx"
            doc=Document()
            doc.add_heading("The Four Movements",level=1)
            doc.add_heading("Other Chapter",level=1)
            doc.save(word)
            self.assertEqual(decorate_docx_chapters(word,images),1)
            html=root/"test.html"
            html.write_text("<html><head></head><body><h1 id='x'>3 The Four Movements</h1><h1>Other Chapter</h1></body></html>")
            self.assertEqual(decorate_html_chapters(html,images),1)
            self.assertEqual(html.read_text().count("bookworks-chapter-art"),3)

    def test_layout_is_deterministic_and_wraps_long_openings(self):
        self.assertEqual(chapter_layout("Holding Space",210),chapter_layout("Holding Space",210))
        self.assertIn(chapter_layout("Holding Space",210)[0],("left","right"))
        self.assertEqual(chapter_layout("Holding Space",30)[0],"center")

    def test_word_uses_float_for_long_chapter(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            artwork=root/"long-opening.png"
            Image.new("RGB",(900,600),"#d0cbbd").save(artwork)
            document=root/"long.docx"
            doc=Document()
            doc.add_heading("Holding Space",level=1)
            for i in range(5):doc.add_paragraph(" ".join(["Long opening paragraph text"]*35))
            doc.save(document)
            self.assertEqual(decorate_docx_chapters(document,{"holding-space":artwork}),1)
            import zipfile
            with zipfile.ZipFile(document) as archive:
                xml=archive.read("word/document.xml")
            self.assertIn(b"wp:anchor",xml)
            self.assertIn(b"wrapSquare",xml)
            # Floating art belongs to the body paragraph; no intervening
            # empty image paragraph should push wrapped text downward.
            output=Document(document)
            self.assertEqual(output.paragraphs[1].text.startswith("Long opening paragraph text"),True)
            self.assertEqual(len(output.paragraphs),6)

    def test_missing_art_never_reserves_blank_space(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            self.assertEqual(chapter_images(root),{})
            html=root/"test.html"
            html.write_text("<html><head></head><body><h1>Test</h1></body></html>")
            self.assertEqual(decorate_html_chapters(html,{}),0)
            self.assertNotIn("bookworks-chapter-art",html.read_text())

if __name__=="__main__": unittest.main()
