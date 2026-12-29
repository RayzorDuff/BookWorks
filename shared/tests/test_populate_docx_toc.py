from __future__ import annotations
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"shared/scripts"))
from populate_docx_toc import populate_toc

class TocTests(unittest.TestCase):
    def test_populates_cached_contents(self):
        xml=b"""<?xml version='1.0'?>
<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'>
<w:body>
<w:sdt><w:sdtPr/><w:sdtContent>
<w:p><w:r><w:instrText> TOC \\o &quot;1-3&quot; </w:instrText></w:r></w:p>
</w:sdtContent></w:sdt>
<w:bookmarkStart w:name='section-preface' w:id='1'/>
<w:p><w:pPr><w:pStyle w:val='Heading1'/></w:pPr><w:r><w:t>1 Preface</w:t></w:r></w:p>
<w:bookmarkStart w:name='section-history' w:id='2'/>
<w:p><w:pPr><w:pStyle w:val='Heading2'/></w:pPr><w:r><w:t>1.1</w:t><w:tab/><w:t>2026 History</w:t></w:r></w:p>
</w:body></w:document>"""
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"input.docx"
            with zipfile.ZipFile(path,"w") as z:z.writestr("word/document.xml",xml)
            self.assertEqual(populate_toc(path),2)
            with zipfile.ZipFile(path) as z:updated=z.read("word/document.xml").decode()
            self.assertIn("1 Preface",updated)
            self.assertIn("1.1 2026 History",updated)
            self.assertIn("bw_toc_0001",updated)
            self.assertIn("Table of Contents",updated)
            self.assertIn("pageBreakBefore",updated)
            self.assertIn("hyperlink",updated)
            self.assertIn("PAGEREF bw_toc_0001",updated)
            self.assertIn("PAGEREF bw_toc_0002",updated)
            self.assertIn("leader",updated)
            self.assertEqual(populate_toc(path),2)

    def test_missing_heading_bookmark_gets_valid_pageref(self):
        xml=b"""<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'>
<w:body><w:sdt><w:sdtContent><w:p><w:r><w:instrText> TOC \\o </w:instrText></w:r></w:p></w:sdtContent></w:sdt>
<w:p><w:pPr><w:pStyle w:val='Heading2'/></w:pPr><w:r><w:t>13.3 Tobacco and sage</w:t></w:r></w:p>
</w:body></w:document>"""
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"book.docx"
            with zipfile.ZipFile(path,"w") as z:z.writestr("word/document.xml",xml)
            self.assertEqual(populate_toc(path),1)
            with zipfile.ZipFile(path) as z:updated=z.read("word/document.xml").decode()
            self.assertIn('w:name="bw_toc_0001"',updated)
            self.assertIn("PAGEREF bw_toc_0001",updated)
            self.assertIn('w:anchor="bw_toc_0001"',updated)

if __name__=="__main__": unittest.main()
