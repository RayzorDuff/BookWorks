from __future__ import annotations
import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"shared/scripts"))
from canva_build_provenance import canva_inputs
from publication_pdf_checks import verify_pdf_fields

class CanvaBuildHardeningTests(unittest.TestCase):
    def test_receipt_records_source_id_and_exact_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            art=root/"holding-space.png"
            art.write_bytes(b"source image")
            art.with_suffix(".json").write_text(json.dumps({
                "asset_id":"MAHYwR5jU5k","updated_at":123,
                "quality":"design-export-1800px","rendition_design_id":"DAHrnd"}))
            result=canva_inputs(style_spec=None,chapter_images={"holding-space":art},
                                cover=None,source_root=root)
            self.assertEqual(len(result),1)
            self.assertEqual(result[0]["asset_id"],"MAHYwR5jU5k")
            self.assertEqual(result[0]["source_path"],"holding-space.png")
            self.assertEqual(len(result[0]["sha256"]),64)

    def test_pdf_validation_rejects_broken_field(self):
        class FakePage:
            def extract_text(self):return "Error: Reference source not found"
        class FakeReader:
            pages=[FakePage()]
        with patch("publication_pdf_checks.PdfReader",return_value=FakeReader()):
            with self.assertRaisesRegex(ValueError,"Unresolved Word field"):
                verify_pdf_fields(Path("book.pdf"))

    def test_optional_archive_root_is_initialized_without_local_config(self):
        # CI does not supply .bookworks.local.yml. Receipt creation must not
        # depend on assignment inside the config-loading try block.
        script = ROOT / "shared/scripts/build_book.py"
        tree = ast.parse(script.read_text(encoding="utf-8"))
        top_level = tree.body
        config_try = next(
            node for node in top_level
            if isinstance(node, ast.Try)
            and any(
                isinstance(child, ast.Name) and child.id == "archive_root"
                for stmt in node.body for child in ast.walk(stmt)
            )
        )
        preceding = top_level[:top_level.index(config_try)]
        self.assertTrue(any(
            isinstance(stmt, ast.Assign)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is None
            and any(
                isinstance(target, ast.Name) and target.id == "archive_root"
                for target in stmt.targets
            )
            for stmt in preceding
        ), "archive_root must default to None before optional local config is read")
