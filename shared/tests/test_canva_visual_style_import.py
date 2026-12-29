from __future__ import annotations
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared/scripts"))
from canva_visual_style_import import to_spec
from canva_style_spec import compile_spec


class CanvaVisualImportTests(unittest.TestCase):
    def fixture(self):
        colors = {"paper": "#F5F2E9", "ink": "#253C35", "heading": "#304E42",
                  "accent": "#9A6748", "muted": "#66736C", "table_header": "#DBE2DA"}
        roles = [("body", 10.5), ("heading1", 23), ("heading2", 15),
                 ("heading3", 12), ("title", 28), ("caption", 8.5)]
        return {
            "schema": "bookworks-canva-elements-v1",
            "style_id": "site-atlas",
            "palette": colors,
            "page": {"margins_in": {"top": 1, "bottom": 1, "left": .9, "right": .9}},
            "elements": [{"role": role, "font_family": "Georgia", "font_size": size,
                          "color": "#253C35"} for role, size in roles],
        }

    def test_formatting_propagates_to_compiler(self):
        snapshot = self.fixture()
        snapshot["elements"][1]["font_size"] = 27
        spec = to_spec(snapshot)
        config, css = compile_spec(spec)
        self.assertEqual(config["docx"]["heading_sizes_pt"][1], 27)
        self.assertIn("font-size:27.0pt", css)

    def test_no_unresolved_font_roles(self):
        snapshot = self.fixture()
        del snapshot["elements"][0]["font_family"]
        with self.assertRaisesRegex(ValueError, "font information"):
            to_spec(snapshot)

    def test_roles_must_be_unique(self):
        snapshot = self.fixture()
        snapshot["elements"].append(snapshot["elements"][0])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            to_spec(snapshot)


if __name__ == "__main__":
    unittest.main()
