from pathlib import Path
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared/scripts"))
from canva_style_spec import compile_spec, load_spec

SPEC = {
    "id": "site-atlas",
    "colors": {
        "paper": "#F5F2E9", "ink": "#253C35", "heading": "#304E42",
        "accent": "#9A6748", "muted": "#66736C", "table_header": "#DBE2DA",
    },
    "typography": {
        "body": "Georgia", "heading": "Arial", "display": "Georgia",
        "body_pt": 10.5, "title_pt": 28, "caption_pt": 8.5,
        "headings_pt": {1: 23, 2: 15, 3: 12},
    },
    "page": {
        "margins_in": {"top": 1, "bottom": 1, "left": 0.9, "right": 0.9},
        "chapter_page_break": True, "header_title": True,
        "footer_page_number": True,
    },
}


class CanvaStyleSpecTests(unittest.TestCase):
    def test_spec_compiles_to_docx_and_html(self):
        config, css = compile_spec(SPEC)
        self.assertEqual(config["id"], "site-atlas")
        self.assertEqual(config["docx"]["body_font"], "Georgia")
        self.assertEqual(config["docx"]["heading_sizes_pt"][1], 23)
        self.assertEqual(config["docx"]["margins_in"]["left"], 0.9)
        self.assertIn("--paper: #F5F2E9", css)
        self.assertIn("h1 {font-family:", css)
        self.assertIn("@media print", css)

    def test_color_change_propagates(self):
        spec = yaml.safe_load(yaml.safe_dump(SPEC))
        spec["colors"]["accent"] = "#AABBCC"
        config, css = compile_spec(spec)
        self.assertEqual(config["docx"]["accent_color"], "AABBCC")
        self.assertIn("--accent: #AABBCC", css)

    def test_invalid_design_rejected(self):
        spec = yaml.safe_load(yaml.safe_dump(SPEC))
        spec["colors"]["accent"] = "red;} body{display:none"
        with self.assertRaises(ValueError):
            compile_spec(spec)

    def test_file_compiler(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "style-spec.yml"
            path.write_text(yaml.safe_dump(SPEC), encoding="utf-8")
            config, _ = load_spec(path)
            self.assertEqual(config["id"], "site-atlas")


if __name__ == "__main__":
    unittest.main()
