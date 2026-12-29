import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "shared/scripts"
EXAMPLE = ROOT / "examples/minimal-collection"
sys.path.insert(0, str(SCRIPTS))

import engine_context  # noqa: E402


class CollectionTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.collection = self.tmp / "collection"
        shutil.copytree(EXAMPLE, self.collection, ignore=shutil.ignore_patterns("build", "output"))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("BOOKWORKS_")}
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"

    def run_script(self, name, *args, cwd=None, collection=None):
        env = dict(self.env)
        if collection:
            env["BOOKWORKS_COLLECTION_ROOT"] = str(collection)
        return subprocess.run(
            [sys.executable, str(SCRIPTS / name), *args], cwd=cwd or self.tmp, env=env,
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )


class CollectionResolutionTests(CollectionTestCase):
    def test_list_and_validate_from_outside_the_engine(self):
        listed = self.run_script("list_books.py", collection=self.collection)
        self.assertEqual(listed.returncode, 0, listed.stdout)
        self.assertIn("Example Field Notes", listed.stdout)
        self.assertNotIn("Sample Farm", listed.stdout)
        validated = self.run_script("validate_books.py", cwd=self.collection)
        self.assertEqual(validated.returncode, 0, validated.stdout)
        self.assertIn("Validated 1 publication(s).", validated.stdout)

    def test_engine_pin_mismatch_fails_clearly(self):
        (self.collection / "bookworks.yml").write_text("id: example-minimal\nengine:\n  version: 0.0.1\n")
        result = self.run_script("list_books.py", collection=self.collection)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires engine 0.0.1", result.stdout)

    def test_publication_outside_the_selected_collection_is_rejected(self):
        other = self.tmp / "other"
        shutil.copytree(self.collection, other)
        result = self.run_script(
            "validate_books.py", "--book", str(other / "publications/field-notes"),
            collection=self.collection,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("outside collection", result.stdout)

    def test_local_config_stays_inside_its_collection(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                engine_context.local_config_path(self.collection),
                self.collection / ".bookworks.local.yml",
            )

    def test_registry_resolves_relative_to_config_and_checks_identity(self):
        config = self.tmp / "registry.yml"
        config.write_text("workspace:\n  publication_roots:\n    example-minimal: collection\n")
        self.assertEqual(
            engine_context.registered_collections(config), {"example-minimal": self.collection}
        )
        config.write_text("workspace:\n  publication_roots:\n    wrong-name: collection\n")
        with self.assertRaisesRegex(engine_context.CollectionError, "does not match"):
            engine_context.registered_collections(config)

    def test_manifest_adapter_cannot_escape_the_publication(self):
        book = self.collection / "publications/field-notes"
        (self.collection / "outside.py").write_text("raise SystemExit('executed')\n")
        data = yaml.safe_load((book / "book.yml").read_text())
        data["build_options"] = {"manifest_adapter": "../../outside.py"}
        (book / "book.yml").write_text(yaml.safe_dump(data))
        result = self.run_script("render_book_manifest.py", str(book), "--out", str(self.tmp / "book.md"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be a file inside the publication", result.stdout)

    def test_chapter_cannot_escape_by_traversal_or_symlink(self):
        secret = self.tmp / "secret.md"
        secret.write_text("# Private\n")
        book = self.collection / "publications/field-notes"
        link = book / "chapters/linked.md"
        link.symlink_to(secret)
        original = yaml.safe_load((book / "book.yml").read_text())
        for chapter in ("chapters/linked.md", "../../../secret.md"):
            (book / "book.yml").write_text(yaml.safe_dump({**original, "chapters": [chapter]}))
            result = self.run_script(
                "render_book_manifest.py", str(book), "--out", str(self.tmp / "book.md"),
            )
            self.assertNotEqual(result.returncode, 0, chapter)
            self.assertIn("escapes its collection", result.stdout)

    def test_output_symlink_cannot_write_into_a_neighbor(self):
        neighbor = self.tmp / "neighbor"
        neighbor.mkdir()
        (self.collection / "publications/field-notes/output").symlink_to(neighbor)
        result = self.run_script("build_book.py", "publications/field-notes", collection=self.collection)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("escapes its collection", result.stdout)
        self.assertEqual(list(neighbor.iterdir()), [])

    def test_same_slug_in_two_collections_is_namespaced(self):
        other = self.tmp / "other"
        shutil.copytree(self.collection, other)
        (other / "bookworks.yml").write_text("id: example-other\n")
        config = self.tmp / "registry.yml"
        config.write_text(
            "workspace:\n  publication_roots:\n    example-minimal: collection\n    example-other: other\n"
        )
        result = self.run_script("list_books.py", "--registry", str(config))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("example-minimal:publications/field-notes", result.stdout)
        self.assertIn("example-other:publications/field-notes", result.stdout)

    def test_collection_without_catalogs_validates(self):
        result = self.run_script("validate_catalogs.py", collection=self.collection)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_engine_core_names_no_private_publication(self):
        slugs = [p.parent.name for p in ROOT.glob("publications/*/book.yml")]
        for name in ("engine_context", "build_book", "render_book_manifest", "build_all_books",
                     "list_books", "validate_books", "publication_styles", "asset_workspaces"):
            source = (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
            # A slug used in an argparse help example is documentation, not behavior.
            behavior = "\n".join(l for l in source.splitlines() if "help=" not in l)
            for slug in slugs:
                self.assertNotIn(slug, behavior, name)


@unittest.skipUnless(shutil.which("pandoc"), "pandoc is required")
class CollectionBuildTests(CollectionTestCase):
    def test_external_collection_builds_without_writing_into_the_engine(self):
        def engine_status():
            return subprocess.check_output(
                ["git", "status", "--porcelain", "--ignored", "build", "publications", "examples"],
                cwd=ROOT, text=True,
            )

        before = engine_status()
        result = self.run_script(
            "build_book.py", "publications/field-notes", collection=self.collection,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        output = self.collection / "publications/field-notes/output"
        html = (output / "field-notes.html").read_text(encoding="utf-8")
        self.assertIn("blue lettuce", html)
        receipt = yaml.safe_load((output / "field-notes-build-receipt.yml").read_text())
        self.assertEqual(receipt["collection_id"], "example-minimal")
        self.assertEqual(receipt["engine_version"], engine_context.engine_version())
        self.assertIsNone(receipt["source_revision"])
        self.assertTrue((self.collection / "build/field-notes").is_dir())
        self.assertEqual(engine_status(), before)


class BoundaryRegressionTests(CollectionTestCase):
    """One test per boundary defect reproduced by independent review."""

    def test_catalog_and_assertion_paths_cannot_read_a_sibling_collection(self):
        from render_generated_content import render_include
        sibling = self.tmp / "sibling/catalogs/notes"
        sibling.mkdir(parents=True)
        (sibling / "secret.yml").write_text("id: secret-record\ntitle: Neighbor\n")
        (self.collection / "catalogs").mkdir(exist_ok=True)
        for catalog in ("../../sibling/catalogs/notes", str(sibling)):
            with self.assertRaises(engine_context.CollectionError):
                render_include("notes", {"catalog": catalog}, self.collection)
        (self.collection / "catalogs/linked").symlink_to(sibling)
        with self.assertRaises(engine_context.CollectionError):
            render_include("notes", {"catalog": "linked"}, self.collection)

    def test_duplicate_slugs_are_rejected(self):
        books = self.collection / "publications"
        shutil.copytree(books / "field-notes", books / "second")
        for args in ((), ("--book", "publications/second")):
            result = self.run_script("validate_books.py", *args, cwd=self.collection)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn("is already used by", result.stdout)

    def test_declared_chapters_cannot_leave_the_collection(self):
        (self.tmp / "outside.md").write_text("# Outside\n")
        book = self.collection / "publications/field-notes/book.yml"
        data = yaml.safe_load(book.read_text())
        data["chapters"] = [*data["chapters"], "../../../outside.md"]
        book.write_text(yaml.safe_dump(data))
        result = self.run_script("validate_books.py", cwd=self.collection)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("leaves the collection", result.stdout)

    def test_engine_commit_pin_is_enforced(self):
        manifest = self.collection / "bookworks.yml"
        manifest.write_text("id: example-minimal\nengine:\n  commit: '" + "0" * 40 + "'\n")
        with self.assertRaisesRegex(engine_context.CollectionError, "pins engine commit"):
            engine_context.load_manifest(self.collection)
        with patch.object(engine_context, "engine_commit", return_value="0" * 40):
            self.assertEqual(engine_context.load_manifest(self.collection)["id"], "example-minimal")

    @unittest.skipUnless(shutil.which("pandoc"), "pandoc is not installed")
    def test_default_canva_workspace_supplies_styles_to_a_build(self):
        style = self.tmp / "art/canva/styles/workspace-only"
        style.mkdir(parents=True)
        spec = (ROOT / "shared/styles/canva-cache/site-atlas.yml").read_text()
        (style / "style-spec.yml").write_text(spec.replace("id: site-atlas", "id: workspace-only"))
        book = self.collection / "publications/field-notes/book.yml"
        data = yaml.safe_load(book.read_text())
        data["presentation"] = {"theme": "workspace-only"}
        data["outputs"] = {"html": True}
        book.write_text(yaml.safe_dump(data))
        (self.collection / ".bookworks.local.yml").write_text(f'asset_roots:\n  canva: "{self.tmp / "art"}"\n')
        result = self.run_script("build_book.py", "publications/field-notes", cwd=self.collection)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("Canva style applied", result.stdout)

    def test_canva_manifest_paths_stay_inside_the_collection(self):
        (self.collection / "bookworks.yml").write_text(
            "id: example-minimal\ncanva_manifests:\n  designs: ../sibling/designs.yml\n")
        with self.assertRaises(engine_context.CollectionError):
            engine_context.canva_settings(self.collection)


if __name__ == "__main__":
    unittest.main()
