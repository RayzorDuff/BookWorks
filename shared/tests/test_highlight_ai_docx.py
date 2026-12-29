from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from highlight_ai_docx import FILL, W, highlight_ai_paragraphs  # noqa: E402

W_NS = W[1:-1]
STYLES_XML = f'''<?xml version="1.0" encoding="UTF-8"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:styleId="Normal" w:type="paragraph"><w:name w:val="Normal"/></w:style>
  <w:style w:styleId="AIAssistedProse" w:type="paragraph"><w:name w:val="AI Assisted Prose"/></w:style>
  <w:style w:styleId="AIAssistedInline" w:type="character"><w:name w:val="AI Assisted Inline"/></w:style>
</w:styles>'''.encode()
DOCUMENT_XML = f'''<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="{W_NS}"><w:body>
  <w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr><w:r><w:t>Author text</w:t></w:r></w:p>
  <w:p><w:pPr><w:pStyle w:val="AIAssistedProse"/></w:pPr><w:r><w:t>AI-assisted text</w:t></w:r></w:p>
  <w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr><w:r><w:t>Author words </w:t></w:r><w:r><w:rPr><w:rStyle w:val="AIAssistedInline"/></w:rPr><w:t>added words</w:t></w:r></w:p>
</w:body></w:document>'''.encode()


class HighlightAiDocxTests(unittest.TestCase):
    def test_only_ai_assisted_style_is_shaded(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "example.docx"
            with ZipFile(path, "w") as archive:
                archive.writestr("word/styles.xml", STYLES_XML)
                archive.writestr("word/document.xml", DOCUMENT_XML)

            self.assertEqual(highlight_ai_paragraphs(path), 2)
            with ZipFile(path) as archive:
                root = ET.fromstring(archive.read("word/document.xml"))
            paragraphs = list(root.iter(W + "p"))
            self.assertIsNone(paragraphs[0].find(f"{W}pPr/{W}shd"))
            shading = paragraphs[1].find(f"{W}pPr/{W}shd")
            self.assertIsNotNone(shading)
            self.assertEqual(shading.get(W + "fill"), FILL)
            runs = list(paragraphs[2].iter(W + "r"))
            self.assertIsNone(runs[0].find(f"{W}rPr/{W}shd"))
            self.assertIsNone(runs[1].find(f"{W}rPr/{W}shd"))
            inline_highlight = runs[1].find(f"{W}rPr/{W}highlight")
            self.assertIsNotNone(inline_highlight)
            self.assertEqual(inline_highlight.get(W + "val"), "yellow")

    def test_inline_highlight_preserves_adjacent_word_characters(self):
        document_xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="{W_NS}"><w:body><w:p><w:pPr/>
  <w:r><w:t>ch</w:t></w:r>
  <w:r><w:rPr><w:rStyle w:val="AIAssistedInline"/></w:rPr><w:t>i</w:t></w:r>
  <w:r><w:t>ldren</w:t></w:r>
</w:p></w:body></w:document>'''.encode()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "inside-word.docx"
            with ZipFile(path, "w") as archive:
                archive.writestr("word/styles.xml", STYLES_XML)
                archive.writestr("word/document.xml", document_xml)
            self.assertEqual(highlight_ai_paragraphs(path), 1)
            with ZipFile(path) as archive:
                root = ET.fromstring(archive.read("word/document.xml"))
            paragraph = next(root.iter(W + "p"))
            self.assertEqual(
                "".join(text.text or "" for text in paragraph.iter(W + "t")),
                "children",
            )
            runs = list(paragraph.iter(W + "r"))
            self.assertEqual(runs[1].find(f"{W}rPr/{W}highlight").get(W + "val"), "yellow")


if __name__ == "__main__":
    unittest.main()
