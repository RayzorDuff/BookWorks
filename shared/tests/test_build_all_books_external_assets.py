from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest
import sys

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "shared/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
SCRIPT = SCRIPTS / "build_all_books.py"

spec = importlib.util.spec_from_file_location("build_all_books", SCRIPT)
mod = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(mod)


class BuildAllBooksExternalAssetsTests(unittest.TestCase):
    def test_book_without_external_manifest_is_buildable(self):
        with tempfile.TemporaryDirectory() as td:
            book = Path(td) / "publication"
            book.mkdir()
            self.assertEqual(mod.unavailable_external_assets(book, {}), [])

    def test_missing_workspace_marks_external_asset_unavailable(self):
        with tempfile.TemporaryDirectory() as td:
            book = Path(td) / "publication"
            book.mkdir()
            (book / "external-assets.yml").write_text(
                yaml.safe_dump(
                    {
                        "assets": [
                            {
                                "source_uri": "bwasset://example-property/concept-images/example.png",
                                "destination": "assets/images/materialized/example.png",
                                "sha256": "a" * 64,
                            }
                        ]
                    },
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                mod.unavailable_external_assets(book, {}),
                ["bwasset://example-property/concept-images/example.png"],
            )

    def test_configured_existing_external_asset_is_available(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            book = tmp / "publication"
            source_root = tmp / "source-root"
            source = source_root / "concept-images/example.png"
            book.mkdir()
            source.parent.mkdir(parents=True)
            source.write_bytes(b"example")
            (book / "external-assets.yml").write_text(
                yaml.safe_dump(
                    {
                        "assets": [
                            {
                                "source_uri": "bwasset://example-property/concept-images/example.png",
                                "destination": "assets/images/materialized/example.png",
                                "sha256": "a" * 64,
                            }
                        ]
                    },
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                mod.unavailable_external_assets(
                    book, {"example-property": source_root}
                ),
                [],
            )


    def test_missing_required_private_markdown_is_skipped_by_aggregate_build(self):
        with tempfile.TemporaryDirectory() as td:
            book = Path(td) / "publication"
            book.mkdir()
            (book / "book.yml").write_text(yaml.safe_dump({
                "profiles": {
                    "monthly-budget": {
                        "generated_content": {
                            "budget": {
                                "renderer": "private_markdown",
                                "workspace": "example-finance",
                                "path": ".bookworks/reports/monthly-budget.md",
                                "required": True,
                            }
                        }
                    }
                }
            }), encoding="utf-8")
            expected = "bwasset://example-finance/.bookworks/reports/monthly-budget.md"
            self.assertEqual(mod.unavailable_private_markdown(book, {}), [expected])
            root = Path(td) / "finance"
            self.assertEqual(mod.unavailable_private_markdown(
                book, {"example-finance": root}
            ), [expected])
            source = root / ".bookworks/reports/monthly-budget.md"
            source.parent.mkdir(parents=True)
            source.write_text("# Private report", encoding="utf-8")
            self.assertEqual(mod.unavailable_private_markdown(
                book, {"example-finance": root}
            ), [])

    def test_optional_private_markdown_does_not_block_aggregate_build(self):
        with tempfile.TemporaryDirectory() as td:
            book = Path(td) / "publication"
            book.mkdir()
            (book / "book.yml").write_text(yaml.safe_dump({
                "generated_content": {
                    "optional": {
                        "renderer": "private_markdown",
                        "workspace": "example-finance",
                        "path": "reports/optional.md",
                        "required": False,
                    }
                }
            }), encoding="utf-8")
            self.assertEqual(mod.unavailable_private_markdown(book, {}), [])

    def test_missing_private_markdown_profiles_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as td:
            book = Path(td) / "publication"
            book.mkdir()
            config = {
                "renderer": "private_markdown",
                "workspace": "example-finance",
                "path": "reports/source-audit.md",
            }
            (book / "book.yml").write_text(yaml.safe_dump({
                "profiles": {
                    "source-audit": {"generated_content": {"audit": config}},
                    "financial-review": {"generated_content": {"audit": config}},
                }
            }), encoding="utf-8")
            self.assertEqual(
                mod.unavailable_private_markdown(book, {}),
                ["bwasset://example-finance/reports/source-audit.md"],
            )


    def test_missing_private_cover_logo_skips_aggregate_build(self):
        with tempfile.TemporaryDirectory() as td:
            book = Path(td) / "publication"
            book.mkdir()
            (book / "book.yml").write_text(yaml.safe_dump({
                "presentation": {
                    "cover_logo": "bookworks-source:example-brand/branding/originals/logo-original.png",
                    "cover_logo_sha256": "a" * 64,
                }
            }), encoding="utf-8")
            uri = "bwasset://example-brand/branding/originals/logo-original.png"
            self.assertEqual(mod.unavailable_private_cover_logo(book, {}), [uri])
            root = Path(td) / "sources" / "example-brand"
            logo = root / "branding/originals/logo-original.png"
            self.assertEqual(mod.unavailable_private_cover_logo(book, {"example-brand": root}), [uri])
            logo.parent.mkdir(parents=True)
            logo.write_bytes(b"logo")
            self.assertEqual(mod.unavailable_private_cover_logo(book, {"example-brand": root}), [])

    def test_invalid_private_cover_logo_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            book = Path(td) / "publication"
            book.mkdir()
            (book / "book.yml").write_text(yaml.safe_dump({
                "presentation": {
                    "cover_logo": "bookworks-source:example-brand/../secret.png",
                }
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid cover_logo"):
                mod.unavailable_private_cover_logo(book, {"example-brand": Path(td)})


if __name__ == "__main__":
    unittest.main()
