"""Portable WordPress deployment ZIP tests."""
import hashlib
import importlib.util
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "package_wordpress_deployment.py"
spec = importlib.util.spec_from_file_location("package_wordpress_deployment", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class DeploymentBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.payload = self.root / "publication.json"
        html = "<div>Approved edition</div>"
        self.payload.write_text(json.dumps({
            "publication_id": "test-publication", "profile": "public",
            "html": html, "html_sha256": hashlib.sha256(html.encode()).hexdigest(),
        }))
        self.output = self.root / "bundle.zip"

    def test_content_only_package(self):
        module.bundle(self.payload, self.output)
        with zipfile.ZipFile(self.output) as zf:
            manifest = json.loads(zf.read("deployment.json"))
            self.assertEqual(manifest["publication_key"], "test-publication:public")
            self.assertEqual(hashlib.sha256(zf.read("publication.json")).hexdigest(),
                             manifest["files"]["publication.json"])

    def test_rejects_tampered_html(self):
        data = json.loads(self.payload.read_text())
        data["html"] = "changed"
        self.payload.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            module.bundle(self.payload, self.output)

    def test_media_package_included(self):
        media = self.root / "media"
        (media / "assets").mkdir(parents=True)
        image = b"example-image"
        (media / "assets" / "photo.png").write_bytes(image)
        (media / "manifest.json").write_text(json.dumps({
            "schema_version": 1, "publication_key": "test-publication:public",
            "assets": [{"filename": "photo.png", "sha256": hashlib.sha256(image).hexdigest()}],
        }))
        module.bundle(self.payload, self.output, media)
        with zipfile.ZipFile(self.output) as zf:
            self.assertEqual(zf.read("media/assets/photo.png"), image)

    def test_rejects_media_from_another_publication(self):
        media = self.root / "media"
        media.mkdir()
        (media / "manifest.json").write_text(json.dumps({
            "schema_version": 1, "publication_key": "another:public", "assets": [],
        }))
        with self.assertRaises(ValueError):
            module.bundle(self.payload, self.output, media)

if __name__ == "__main__":
    unittest.main()
