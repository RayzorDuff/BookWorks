"""Print production checks on synthetic content only."""
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
from pypdf import PdfReader, PdfWriter

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared" / "scripts"))
from book_print import artifact, digest, load, sheet, text, write_record
from build_composite import plan
from paperback_cover import geometry, render
from pdf_backend import (Drawing, add_link, highlights, link_targets, outline, page_texts,
                         remove_all_text, remove_footer_text, render as render_page,
                         save, set_outline)
from print_production import SPEC as SPEC_PATH, add_interior_bleed, inspect, verify_package
from publication_cover import prepend_pdf_cover

SPEC = ROOT / SPEC_PATH
ITEM = dict(label="Sample edition", theme="fields", background="123B40", accent="F4BA66",
            lines=["Sample", "Volume"], heading="Sample heading", description="Sample description.",
            detail="Sample detail.", edition="Sample season")


class PrintProductionTests(unittest.TestCase):
    def test_restricted_composite_requires_matching_components(self):
        book = {"parts": [{"slug": "one"}, {"slug": "two"}], "profiles": {
            "full": {"component_profiles": ["default", "research"]},
            "shared-copy": {"privacy": "restricted", "human_review_required": True,
                            "component_profiles": ["shared-copy", "shared-copy"]}}}
        self.assertEqual([name for _, name in plan(book, "full")], ["default", "research"])
        self.assertEqual(len(plan(book, "shared-copy")), 2)
        for wrong in (["shared-copy", "default"], ["shared-copy"]):
            book["profiles"]["shared-copy"]["component_profiles"] = wrong
            with self.assertRaises(ValueError):
                plan(book, "shared-copy")

    def test_spine_and_cover(self):
        spec = load(SPEC)
        with self.assertRaises(ValueError):
            geometry(31, spec)
        self.assertAlmostEqual(geometry(444, spec)["spine_in"], 1.06)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"wrap.pdf"
            dims = render(path, ITEM, "0.1.0", "Author", 84, spec)
            self.assertFalse(dims["project_template_checked"])
            self.assertAlmostEqual(dims["spread_in"][0], 17.25+.06+84/444)
            self.assertEqual(inspect(path, spread=dims["spread_in"])["pages"], 1)
            with self.assertRaises(ValueError):
                render(path.with_name("wrong.pdf"), ITEM, "0.1.0", "Author", 110, spec, path)

    def test_highlight_detection(self):
        drawing = Drawing()
        text(sheet(drawing), 72, 90, "Original")
        self.assertFalse(highlights(drawing.to_bytes()))
        drawing.pages[0].rect((72, 100, 170, 120), fill=(1, .98, .81))
        self.assertEqual(highlights(drawing.to_bytes()), [1])

    def test_footer_removal_leaves_body_text(self):
        drawing = Drawing()
        page = sheet(drawing)
        text(page, 72, 90, "Body stays")
        text(page, 72, 700, "Last body line")
        text(page, 72, 750, "Built today")
        writer = PdfWriter(clone_from=drawing.reader())
        remove_footer_text(writer.pages[0], 733)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"out.pdf"
            save(writer, path)
            found = page_texts(path)[0]
            self.assertIn("Body stays", found)
            self.assertIn("Last body line", found)
            self.assertNotIn("Built", found)
            remove_all_text(writer, writer.pages[0])
            save(writer, path)
            self.assertEqual(page_texts(path)[0].strip(), "")

    def test_receipt_must_bind_profile_version_and_bytes(self):
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/"example.pdf"
            file.write_bytes(b"example")
            receipt = file.with_suffix(".yml")
            entry = dict(filename=file.name, profile="parent-facing", publication_version="0.1.0",
                         format="pdf", sha256=digest(file), size_bytes=7)
            write_record(receipt, dict(publication_id="atlas", publication_version="0.1.0", artifacts=[entry]))
            self.assertEqual(artifact("atlas", "parent-facing", file, receipt, "0.1.0"), entry)
            for profile, version in (("default", "0.1.0"), ("parent-facing", "0.2.0")):
                with self.assertRaises(ValueError):
                    artifact("atlas", profile, file, receipt, version)
            file.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                artifact("atlas", "parent-facing", file, receipt, "0.1.0")

    def test_interior_bleed_preserves_trim_and_links(self):
        spec = load(SPEC)
        self.assertEqual(spec["interior_bleed_in"], .125)
        with TemporaryDirectory() as tmp:
            old, new = Path(tmp)/"trim.pdf", Path(tmp)/"bleed.pdf"
            drawing = Drawing()
            text(sheet(drawing), 72, 90, "First")
            text(sheet(drawing), 72, 90, "Second")
            writer = PdfWriter(clone_from=drawing.reader())
            add_link(writer, 0, (72, 75, 110, 95), 1)
            set_outline(writer, [[1, "Second", 2]])
            save(writer, old)
            with self.assertRaisesRegex(ValueError, "size"):
                inspect(old, spec=spec)
            before = render_page(old).tobytes()
            rect = PdfReader(old).pages[0]["/Annots"][0].get_object()["/Rect"]
            writer = PdfWriter(clone_from=old)
            for page in writer.pages:
                add_interior_bleed(page, spec)
            save(writer, new)
            self.assertEqual(inspect(new, spec=spec)["pdf_size_in"], [8.75, 11.25])
            result = PdfReader(new)
            self.assertEqual([float(v) for v in result.pages[0].trimbox], [0, 0, 612, 792])
            self.assertEqual([float(v) for v in result.pages[0].mediabox], [-9, -9, 621, 801])
            self.assertEqual(render_page(new, clip=(9, 9, 621, 801)).tobytes(), before)
            self.assertEqual(result.pages[0]["/Annots"][0].get_object()["/Rect"], rect)
            self.assertEqual(link_targets(result, 0), [1])
            self.assertEqual(outline(result), [[1, "Second", 2]])

    def test_outline_survives_cover(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"body.pdf"
            image = path.with_suffix(".png")
            Image.new("RGB", (85, 110), "white").save(image)
            drawing = Drawing()
            text(sheet(drawing), 72, 90, "First")
            writer = PdfWriter(clone_from=drawing.reader())
            set_outline(writer, [[1, "First", 1]])
            save(writer, path)
            prepend_pdf_cover(path, image)
            self.assertEqual(outline(PdfReader(path)), [[1, "First", 2]])

    def test_pdf_tooling_needs_no_pymupdf(self):
        modules = ("pdf_backend, book_print, print_images, paperback_cover, print_production, "
                   "build_composite, email_pdf_renderer, canva_theme_art, canva_page_art_fetch")
        code = ("import sys; sys.modules['fitz'] = sys.modules['pymupdf'] = None; "
                "import " + modules)
        subprocess.run([sys.executable, "-c", code], cwd=ROOT / "shared" / "scripts", check=True,
                       env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))

    def test_unlisted_artifacts_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path/"SHA256SUMS").write_text("")
            (path/"editorial.pdf").write_bytes(b"unexpected")
            with self.assertRaises(ValueError):
                verify_package(path)
