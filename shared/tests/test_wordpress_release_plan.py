"""Publication-declared WordPress media plans, on synthetic manifests."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from engine_context import CollectionError, scoped_artifact_root
from wordpress_approve_book import deploy_script, media_plan

BOOK = Path("publications/sample")


class MediaPlanTests(unittest.TestCase):
    def test_only_declared_profiles_are_releasable(self):
        for metadata in ({}, {"wordpress_release": {"profiles": ["public"]}}):
            with self.assertRaises(ValueError):
                media_plan(metadata, "internal", BOOK, {})

    def test_images_resolve_from_book_or_workspace(self):
        plan = {"profiles": "*", "images_dir": "art", "images": [["chapter-01", "one.png", "One"]]}
        cover, files, register = media_plan({"wordpress_release": plan}, "any", BOOK, {})
        self.assertEqual((cover, register, files[0][1]), (True, False, BOOK / "art/one.png"))
        plan["images_workspace"] = "sample"
        with self.assertRaises(ValueError):
            media_plan({"wordpress_release": plan}, "any", BOOK, {})
        _, files, _ = media_plan({"wordpress_release": plan}, "any", BOOK, {"asset_roots": {"sample": "/srv/sample"}})
        self.assertEqual(files[0][1], Path("/srv/sample/art/one.png"))


class ScopedArtifactRootTests(unittest.TestCase):
    def test_legacy_root_applies_without_a_scoped_map(self):
        self.assertEqual(scoped_artifact_root({"artifact_root": "/srv/all"}, BOOK), "/srv/all")

    def test_scoped_map_never_falls_back(self):
        root = Path(__file__).resolve().parents[2] / "examples" / "minimal-collection"
        config = {"artifact_root": "/srv/all", "artifact_roots": {"someone-else": "/srv/other"}}
        self.assertEqual(scoped_artifact_root(config, root), "")
        with self.assertRaises(CollectionError):
            scoped_artifact_root({"artifact_roots": "/srv/all"}, root)


class DeployAdapterTests(unittest.TestCase):
    def test_generic_adapter_is_the_default(self):
        script = deploy_script({}, "native", "", Path.cwd())
        self.assertIn("BOOKWORKS_DEPLOY_COMMAND", script)
        self.assertIn('--style "native"', script)

    def test_collection_adapter_is_filled_in_and_confined(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "deploy.sh").write_text("run __STYLE__ __PROTECTED__\n")
            metadata = {"wordpress_release": {"deploy_adapter": "deploy.sh"}}
            self.assertEqual(deploy_script(metadata, "native", "x.sh", root), "run native x.sh\n")
            for outside in ("../deploy.sh", "/etc/hostname", "missing.sh"):
                metadata["wordpress_release"]["deploy_adapter"] = outside
                with self.assertRaises(ValueError):
                    deploy_script(metadata, "native", "", root)
