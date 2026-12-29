from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from normalize_docx_tables import W, balanced_widths, normalize_docx_tables


class NormalizeDocxTablesTests(unittest.TestCase):
    def test_balancing_preserves_total_and_minimums(self):
        result = balanced_widths([43, 736, 2620, 4520])
        self.assertEqual(sum(result), 9360)
        self.assertTrue(all(width >= 1000 for width in result))
        self.assertLessEqual(max(result) - min(result), 1)

    def test_six_column_audit_table_is_not_changed(self):
        widths = [654, 1505, 2160, 1636, 785, 1178]
        self.assertEqual(balanced_widths(widths), widths)

    def test_docx_grid_and_cell_widths_are_rewritten(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "table.docx"
            document = f'''<?xml version="1.0" encoding="UTF-8"?>
<w:document xmlns:w="{W[1:-1]}"><w:body><w:tbl>
<w:tblPr><w:tblW w:w="7919" w:type="dxa"/></w:tblPr>
<w:tblGrid><w:gridCol w:w="490"/><w:gridCol w:w="7429"/></w:tblGrid>
<w:tr><w:tc><w:tcPr><w:tcW w:w="490" w:type="dxa"/></w:tcPr><w:p/></w:tc>
<w:tc><w:tcPr><w:tcW w:w="7429" w:type="dxa"/></w:tcPr><w:p/></w:tc></w:tr>
</w:tbl></w:body></w:document>'''.encode()
            with ZipFile(path, "w", ZIP_DEFLATED) as archive:
                archive.writestr("word/document.xml", document)
                archive.writestr("[Content_Types].xml", "<Types/>")
            self.assertEqual(normalize_docx_tables(path), 1)
            with ZipFile(path) as archive:
                root = ET.fromstring(archive.read("word/document.xml"))
            table = next(root.iter(W + "tbl"))
            grid = [int(column.get(W + "w")) for column in table.find(W + "tblGrid")]
            cells = [int(cell.find(W + "tcPr").find(W + "tcW").get(W + "w")) for cell in table.find(W + "tr")]
            self.assertEqual(grid, cells)
            self.assertEqual(grid, [4680, 4680])


if __name__ == "__main__":
    unittest.main()
