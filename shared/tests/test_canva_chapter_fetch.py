from __future__ import annotations
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"shared/scripts"))
import canva_chapter_fetch as f

class CanvaChapterFetchTests(unittest.TestCase):
    def test_creates_rendition_design_with_source_asset(self):
        def fake_api(path,token,payload=None):
            self.assertEqual(path,"/designs")
            self.assertEqual(payload["asset_id"],"MAHYwSpOAs8")
            self.assertEqual(payload["design_type"]["type"],"custom")
            return {"design":{"id":"DAHrender123"}}
        with patch.object(f,"api",side_effect=fake_api):
            self.assertEqual(f._create_rendition("token","MAHYwSpOAs8","the-four-movements"),"DAHrender123")

    def test_png_export_fetches_actual_export_not_thumbnail(self):
        png=b"\x89PNG\r\n\x1a\n"+b"data"
        def fake_api(path,token,payload=None):
            if path=="/exports":return {"job":{"id":"export-job","status":"success","urls":["https://export-download.canva.com/path"]}}
            raise AssertionError(path)
        with patch.object(f,"api",side_effect=fake_api),patch.object(f,"request",return_value=png):
            self.assertEqual(f._export_png("token","DAHrender123"),png)

if __name__=="__main__":unittest.main()
