from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared" / "scripts"))

from materialize_publication_assets import materialize  # noqa: E402


class MaterializePublicationAssetsTests(unittest.TestCase):
    def test_materializes_and_verifies_external_asset(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            workspace = temp / "workspace"
            source = workspace / "concept-images" / "sample.png"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"example-image-bytes")
            checksum = hashlib.sha256(source.read_bytes()).hexdigest()

            config = temp / ".bookworks.local.yml"
            config.write_text(
                yaml.safe_dump({"asset_roots": {"example-property": str(workspace)}}),
                encoding="utf-8",
            )
            book = temp / "publication"
            book.mkdir()
            (book / "external-assets.yml").write_text(
                yaml.safe_dump(
                    {
                        "version": 1,
                        "assets": [
                            {
                                "id": "sample",
                                "source_uri": "bwasset://example-property/concept-images/sample.png",
                                "destination": "assets/images/materialized/sample.png",
                                "sha256": checksum,
                            }
                        ],
                    },
                    sort_keys=False,
                ),
                encoding="utf-8",
            )

            written = materialize(book, config_path=config)
            target = book / "assets/images/materialized/sample.png"
            self.assertEqual(written, [target.resolve()])
            self.assertEqual(target.read_bytes(), b"example-image-bytes")

    def test_optional_asset_missing_workspace_builds_without_graphic(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            config = temp / ".bookworks.local.yml"
            config.write_text("asset_roots: {}\n", encoding="utf-8")
            book = temp / "publication"
            book.mkdir()
            stale = book / "assets" / "images" / "materialized" / "cover.png"
            stale.parent.mkdir(parents=True)
            stale.write_bytes(b"old-cover")
            (book / "external-assets.yml").write_text(
                yaml.safe_dump({"assets": [{
                    "source_uri": "bwasset://example-brand/canva/example/cover.png",
                    "destination": "assets/images/materialized/cover.png",
                    "optional": True,
                    "sha256": "0" * 64,
                }]}),
                encoding="utf-8",
            )
            self.assertEqual(materialize(book, config_path=config), [])
            self.assertFalse(stale.exists())

    def test_optional_changed_source_without_approved_copy_is_omitted(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            workspace = temp / "sources"
            source = workspace / "canva" / "example" / "cover.png"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"changed-art")
            config = temp / ".bookworks.local.yml"
            config.write_text(yaml.safe_dump({"asset_roots": {"example-brand": str(workspace)}}))
            book = temp / "publication"
            book.mkdir()
            (book / "external-assets.yml").write_text(
                yaml.safe_dump({"assets": [{
                    "source_uri": "bwasset://example-brand/canva/example/cover.png",
                    "destination": "assets/images/materialized/cover.png",
                    "optional": True,
                    "sha256": "0" * 64,
                }]}),
            )
            self.assertEqual(materialize(book, config_path=config), [])
            self.assertFalse((book / "assets/images/materialized/cover.png").exists())

    def test_optional_changed_source_retains_approved_materialized_cover(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            workspace=root/"sources"
            source=workspace/"canva"/"example"/"cover.png"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"new-unapproved")
            book=root/"publication"
            book.mkdir()
            approved=book/"assets/images/materialized/cover.png"
            approved.parent.mkdir(parents=True)
            approved.write_bytes(b"approved")
            config=root/".bookworks.local.yml"
            config.write_text(yaml.safe_dump({"asset_roots":{"example-brand":str(workspace)}}))
            (book/"external-assets.yml").write_text(yaml.safe_dump({"assets":[{
                "source_uri":"bwasset://example-brand/canva/example/cover.png",
                "destination":"assets/images/materialized/cover.png",
                "optional":True,
                "sha256":hashlib.sha256(b"approved").hexdigest(),
            }]}))
            self.assertEqual(materialize(book,config_path=config),[approved.resolve()])
            self.assertEqual(approved.read_bytes(),b"approved")

    def test_optional_changed_source_uses_approved_revision(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            workspace=root/"sources"
            source=workspace/"canva/example/cover.png"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"new")
            revision=source.parent/"revisions"/"old"/"cover.png"
            revision.parent.mkdir(parents=True)
            revision.write_bytes(b"approved")
            book=root/"publication"
            book.mkdir()
            config=root/".bookworks.local.yml"
            config.write_text(yaml.safe_dump({"asset_roots":{"example-brand":str(workspace)}}))
            (book/"external-assets.yml").write_text(yaml.safe_dump({"assets":[{
                "source_uri":"bwasset://example-brand/canva/example/cover.png",
                "destination":"assets/images/materialized/cover.png",
                "optional":True,
                "sha256":hashlib.sha256(b"approved").hexdigest(),
            }]}))
            target=book/"assets/images/materialized/cover.png"
            self.assertEqual(materialize(book,config_path=config),[target.resolve()])
            self.assertEqual(target.read_bytes(),b"approved")

    def test_required_asset_without_workspace_is_only_omitted_in_explicit_ci_preview(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config = root / ".bookworks.local.yml"
            config.write_text("asset_roots: {}\n", encoding="utf-8")
            book = root / "publication"
            book.mkdir()
            target = book / "assets/images/materialized/sample.png"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"stale")
            (book / "external-assets.yml").write_text(yaml.safe_dump({"assets": [{
                "source_uri": "bwasset://example-property/sample.png",
                "destination": "assets/images/materialized/sample.png",
                "sha256": "0" * 64,
            }]}), encoding="utf-8")
            for env in (
                {"GITHUB_ACTIONS": "false", "BOOKWORKS_CI_ALLOW_MISSING_EXTERNAL_ART": "1"},
                {"GITHUB_ACTIONS": "true", "BOOKWORKS_CI_ALLOW_MISSING_EXTERNAL_ART": "0"},
            ):
                with patch.dict(os.environ, env):
                    with self.assertRaisesRegex(FileNotFoundError, "not configured"):
                        materialize(book, config_path=config)
            with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "BOOKWORKS_CI_ALLOW_MISSING_EXTERNAL_ART": "1"}):
                self.assertEqual(materialize(book, config_path=config), [])
                self.assertFalse(target.exists())
                # Configured but missing source is a real error, even in CI.
                config.write_text(yaml.safe_dump({"asset_roots": {"example-property": str(root / "workspace")}}))
                with self.assertRaisesRegex(FileNotFoundError, "unavailable"):
                    materialize(book, config_path=config)

    def test_rejects_checksum_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            workspace = temp / "workspace"
            source = workspace / "concept-images" / "sample.png"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"wrong")
            config = temp / ".bookworks.local.yml"
            config.write_text(
                yaml.safe_dump({"asset_roots": {"example-property": str(workspace)}}),
                encoding="utf-8",
            )
            book = temp / "publication"
            book.mkdir()
            (book / "external-assets.yml").write_text(
                yaml.safe_dump(
                    {
                        "assets": [
                            {
                                "source_uri": "bwasset://example-property/concept-images/sample.png",
                                "destination": "assets/images/materialized/sample.png",
                                "sha256": "0" * 64,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
                materialize(book, config_path=config)


if __name__ == "__main__":
    unittest.main()
