"""Archive generated imagery from one checkout and restore it into a fresh one."""
import contextlib
import io
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publication_assets as assets  # noqa: E402

BOOK = Path("publications/field-atlas")
MAP = "publications/field-atlas/assets/maps/parcel-context/one.png"
RESEARCH = "research/site/maps/screen.png"


class PublicationAssetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name).resolve()
        self.old, self.new = self.checkout("old"), self.checkout("new")
        for name in (MAP, RESEARCH):
            (self.old / name).parent.mkdir(parents=True)
            (self.old / name).write_bytes(name.encode())
        folder_art = self.old / BOOK / "assets/images/chapter-art/opening.png"
        folder_art.parent.mkdir(parents=True)
        folder_art.write_bytes(b"opening")
        art = self.old / ".bookworks/canva/canva/chapter-art/field-atlas/cover.png"
        art.parent.mkdir(parents=True)
        art.write_bytes(b"art")
        self.store = self.tmp / "archive"
        self.quiet = contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())
        for context in self.quiet:
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)

    def checkout(self, name):
        root = self.tmp / name
        chapters = root / BOOK / "chapters"
        chapters.mkdir(parents=True)
        (root / BOOK / "book.yml").write_text("slug: field-atlas\nversion: 0.2.0\n")
        (chapters / "01.md").write_text(
            "![Map](publications/field-atlas/assets/maps/parcel-context/one.png)\n"
            "![Screen](research/site/maps/screen.png)\n"
            "![Web](https://example.invalid/x.png)\n")
        return root

    def test_fresh_checkout_is_completed_from_the_archive(self):
        self.assertEqual(assets.materialize_assets(self.new, assets.Archive(self.new, str(self.store))), 2)
        self.assertEqual(assets.archive_assets(self.old, assets.Archive(self.old, str(self.store))), 0)
        archive = assets.Archive(self.new, str(self.store))
        self.assertEqual({r["status"] for r in assets.survey(self.new, archive)}, {"archived"})
        self.assertEqual(assets.materialize_assets(self.new, archive), 0)
        self.assertEqual((self.new / MAP).read_bytes(), MAP.encode())
        self.assertEqual((self.new / BOOK / "assets/images/chapter-art/opening.png").read_bytes(), b"opening")
        self.assertEqual((self.new / ".bookworks/canva/canva/chapter-art/field-atlas/cover.png").read_bytes(), b"art")
        self.assertEqual({r["status"] for r in assets.survey(self.new, archive)}, {"present"})

    def test_corrupted_copy_is_rejected_and_archived_copy_is_not_overwritten(self):
        archive = assets.Archive(self.old, str(self.store))
        assets.archive_assets(self.old, archive)
        (self.store / "publication-assets/field-atlas" / MAP).write_bytes(b"damaged")
        self.assertEqual(assets.materialize_assets(self.new, assets.Archive(self.new, str(self.store))), 2)
        self.assertFalse((self.new / MAP).exists())
        self.assertEqual(assets.archive_assets(self.old, archive), 1)
        self.assertEqual((self.store / "publication-assets/field-atlas" / MAP).read_bytes(), b"damaged")

    def test_existing_map_archives_are_read_including_an_earlier_edition(self):
        legacy = self.tmp / "legacy"
        maps = legacy / "property-maps/field-atlas/0.1.0"
        maps.mkdir(parents=True)
        (maps / "one.png").write_bytes(b"earlier")
        (maps / "parcel-context-map-manifest.yml").write_text(yaml.safe_dump(
            {"maps": [{"png": "x/one.png", "png_sha256": assets.digest(maps / "one.png")}]}))
        research = legacy / "research-maps/site/maps"
        research.mkdir(parents=True)
        (research / "screen.png").write_bytes(b"screen")
        archive = assets.Archive(self.new, str(self.store), [str(legacy)])
        self.assertEqual(assets.materialize_assets(self.new, archive), 0)
        self.assertEqual((self.new / MAP).read_bytes(), b"earlier")
        self.assertEqual((self.new / RESEARCH).read_bytes(), b"screen")


    def outside(self, name="outside"):
        folder = self.tmp / name
        folder.mkdir()
        (folder / "keep.txt").write_text("untouched")
        return folder

    def contents(self, folder):
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def link(self, path, target):
        if path.is_dir():
            shutil.rmtree(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)

    def test_materialize_never_writes_through_a_link_out_of_the_collection(self):
        assets.archive_assets(self.old, assets.Archive(self.old, str(self.store)))
        for linked in (BOOK / "assets", Path("research/site"), Path(".bookworks")):
            with self.subTest(linked=linked):
                new, outside = self.checkout(f"new-{linked.name}"), self.outside(f"out-{linked.name}")
                before = self.contents(outside)
                self.link(new / linked, outside)
                self.assertEqual(assets.materialize_assets(new, assets.Archive(new, str(self.store))), 2)
                self.assertEqual(self.contents(outside), before)

    def test_materialize_rejects_a_dangling_link_at_the_destination(self):
        assets.archive_assets(self.old, assets.Archive(self.old, str(self.store)))
        target = self.outside() / "created.png"
        self.link(self.new / MAP, target)
        self.assertEqual(assets.materialize_assets(self.new, assets.Archive(self.new, str(self.store))), 2)
        self.assertFalse(target.exists())

    def test_archive_never_writes_or_reads_through_an_escaping_link(self):
        outside = self.outside()
        before = self.contents(outside)
        (self.store / "publication-assets").mkdir(parents=True)
        self.link(self.store / "publication-assets/field-atlas", outside)
        self.assertEqual(assets.archive_assets(self.old, assets.Archive(self.old, str(self.store))), 1)
        self.assertEqual(self.contents(outside), before)
        (self.old / MAP).unlink()
        self.link(self.old / MAP, outside / "keep.txt")
        clean = self.tmp / "clean-archive"
        self.assertEqual(assets.archive_assets(self.old, assets.Archive(self.old, str(clean))), 1)
        self.assertFalse((clean / "publication-assets/field-atlas" / MAP).exists())

    def test_make_passes_a_fallback_path_containing_spaces_as_one_argument(self):
        root = Path(__file__).resolve().parents[2]
        makefile = next(p for p in (root / "collection.mk", root / "engine-overlay/collection.mk",
                                    root / "Makefile") if p.is_file())
        value = f"{self.tmp}/My Drive/artifacts:{self.tmp}/other"
        for target in ("assets-materialize", "assets-verify"):
            done = subprocess.run(["make", "--no-print-directory", "-n", "-f", str(makefile), target, f"FROM={value}", "PYTHON=python"],
                                  cwd=self.tmp, capture_output=True, text=True, check=True)
            words = shlex.split(done.stdout.strip().splitlines()[-1])
            self.assertEqual([words[i + 1] for i, w in enumerate(words) if w == "--from"], [value])


if __name__ == "__main__":
    unittest.main()
