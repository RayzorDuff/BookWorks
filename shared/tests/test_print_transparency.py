"""Soft-masked illustrations in print interiors, on synthetic pages only.

The page shapes mirror what the renderers write: a figure included by XeLaTeX
arrives as nested forms under stacked transforms, and LibreOffice draws images
directly while sharing one resource dictionary across pages.
"""
from io import BytesIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageChops, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject,
                           NameObject)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared" / "scripts"))
from book_print import load, sheet, text
from pdf_backend import (Drawing, add_link, link_targets, masked_draws, outline, page_texts,
                         placements, render, save, set_outline)
from print_production import SPEC, flatten_transparency, inspect, interior

# Stacked transforms with negative offsets, one operator per line.
STACKED = b"""q
1 0 0 1 72 720 cm
q
0.52 0 0 0.52 0 -168.481 cm
q
1 0 0 1 0 -351.002 cm
/Fm2 Do
Q
Q
Q
"""


def name(value):
    return NameObject("/" + value)


def masked_image(writer, size=(900, 675)):
    """A green disc on a fully transparent black field, as an image with a soft mask."""
    picture = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(picture).ellipse((size[0]*.2, size[1]*.2, size[0]*.8, size[1]*.8), fill=(30, 120, 70, 255))
    data = BytesIO()
    picture.save(data, "PNG")
    drawing = Drawing()
    drawing.new_page(*size).image((0, 0, *size), data.getvalue())
    page = writer.add_page(drawing.reader().pages[0])
    ref = next(iter(page["/Resources"]["/XObject"].values()))
    del writer.pages[-1]
    return ref


def form(writer, content, box, **resources):
    stream = DecodedStreamObject()
    stream.set_data(content)
    stream.update({name("Type"): name("XObject"), name("Subtype"): name("Form"),
                   name("BBox"): ArrayObject([FloatObject(v) for v in box]),
                   name("Resources"): DictionaryObject({name("XObject"): DictionaryObject(
                       {name(k): v for k, v in resources.items()})})})
    return writer._add_object(stream)


def add_drawing(writer, page, content, **xobjects):
    """Append drawing commands and their XObjects to a page that already has text."""
    resources = page["/Resources"].get_object()
    table = resources.setdefault(name("XObject"), DictionaryObject()).get_object()
    table.update({name(k): v for k, v in xobjects.items()})
    stream = DecodedStreamObject()
    stream.set_data(page.get_contents().get_data() + b"\n" + content)
    page.replace_contents(stream)


def pages(*lines):
    drawing = Drawing()
    for line in lines:
        page = sheet(drawing)
        text(page, 72, 90, line)
        text(page, 72, 600, "Caption below the figure")
    return PdfWriter(clone_from=drawing.reader())


def nested_figure(writer, index, matrix=b""):
    group = form(writer, b"q 900 0 0 675 0 0 cm /Im Do Q", (0, 0, 900, 675), Im=masked_image(writer))
    figure = form(writer, b"q 0.9 g 0 0 40 675 re f Q /Inner Do", (0, 0, 900, 675), Inner=group)
    add_drawing(writer, writer.pages[index], matrix + STACKED, Fm2=figure)


def as_reader(writer):
    data = BytesIO()
    writer.write(data)
    return data.getvalue()


def masked(page):
    return any("/SMask" in image for image, _, _ in placements(page))


def differs(a, b):
    change = ImageChops.difference(a, b).convert("L")
    return sum(change.histogram()[65:]) / (change.width * change.height)


class PrintTransparencyTests(unittest.TestCase):
    def test_nested_figure_under_stacked_transforms(self):
        writer = pages("Live heading")
        nested_figure(writer, 0)
        source = as_reader(writer)
        self.assertTrue(masked(writer.pages[0]))
        flatten_transparency(writer, 0, source)
        self.assertFalse(masked(writer.pages[0]))
        result = as_reader(writer)
        self.assertLess(differs(render(source), render(result)), .005)
        self.assertIn("Live heading", page_texts(result)[0])
        self.assertIn("Caption below the figure", page_texts(result)[0])
        [(image, _, width)] = placements(writer.pages[0])
        self.assertAlmostEqual(image["/Width"] * 72 / width, 450, delta=2)

    def test_direct_images_ignore_shared_undrawn_resources(self):
        writer = pages("First", "Second")
        shared = DictionaryObject({name("Unused"): form(writer, b"/Im Do", (0, 0, 9, 9), Im=masked_image(writer)),
                                   name("Im1"): masked_image(writer, (400, 300)),
                                   name("Im2"): masked_image(writer, (300, 200))})
        add_drawing(writer, writer.pages[0], b"q 300 0 0 225 100 300 cm /Im1 Do Q", **{k[1:]: v for k, v in shared.items()})
        add_drawing(writer, writer.pages[1], b"q 300 0 0 200 100 300 cm /Im2 Do Q", **{k[1:]: v for k, v in shared.items()})
        source = as_reader(writer)
        self.assertEqual([len(masked_draws(page)) for page in writer.pages], [1, 1])
        for index in range(2):
            flatten_transparency(writer, index, source)
        result = as_reader(writer)
        for index, size in enumerate([(400, 300), (300, 200)]):
            self.assertFalse(masked(writer.pages[index]))
            [(image, _, _)] = placements(writer.pages[index])
            self.assertEqual((image["/Width"], image["/Height"]), size)
            self.assertLess(differs(render(source, index), render(result, index)), .005)

    def test_transparency_over_colour_stops_the_run(self):
        writer = pages("Over colour")
        add_drawing(writer, writer.pages[0], b"q .8 .2 .1 rg 100 300 300 225 re f Q q 300 0 0 225 100 300 cm /Im1 Do Q",
                    Im1=masked_image(writer))
        with self.assertRaisesRegex(ValueError, "not over plain paper"):
            flatten_transparency(writer, 0, as_reader(writer))

    def test_rotated_figure_stops_the_run(self):
        writer = pages("Rotated")
        nested_figure(writer, 0, matrix=b"q 0 1 -1 0 612 0 cm Q 0.98 0.17 -0.17 0.98 40 -40 cm\n")
        with self.assertRaisesRegex(ValueError, "Rotated"):
            flatten_transparency(writer, 0, as_reader(writer))

    def test_interior_passes_preflight(self):
        """End to end: live text, fonts, links, bookmarks, bleed and an oversized masked image."""
        item = dict(slug="sample-volume", theme="fields", note="A sample note.",
                    footer="Sample", edition="Sample season")
        with TemporaryDirectory() as tmp:
            source, output = Path(tmp) / "body.pdf", Path(tmp) / "interior.pdf"
            writer = pages("Cover", "Nested figure", "Large image")
            nested_figure(writer, 1)
            add_drawing(writer, writer.pages[2], b"q 144 0 0 108 100 300 cm /Big Do Q",
                        Big=masked_image(writer, (6000, 4500)))  # past pypdf's own limit
            add_link(writer, 0, (72, 75, 200, 95), 2)
            set_outline(writer, [[1, "Figure", 2]])
            save(writer, source)
            before = render(source, 2)
            spec = load(ROOT / SPEC)
            interior(source, output, item, "0.1.0", "Author", spec)
            report = inspect(output, spec=spec)
            self.assertEqual((report["pages"], report["bookmarks"]), (4, 1))
            result = PdfReader(output)
            self.assertEqual(outline(result), [[1, "Figure", 3]])
            self.assertEqual(link_targets(result, 0), [3])
            self.assertEqual([float(v) for v in result.pages[0].mediabox], [-9, -9, 621, 801])
            self.assertFalse(any(masked(page) for page in result.pages))
            self.assertIn("Nested figure", page_texts(output)[2])
            # Downsampled to 600 ppi, with transparent areas still white rather than black.
            self.assertLess(differs(before, render(output, 3, clip=(9, 9, 621, 801))), .005)
            [(image, _, width)] = placements(result.pages[3])
            self.assertLessEqual(image["/Width"] * 72 / width, 600)

    def test_collection_print_targets_render_with_xelatex(self):
        fragment = next(p for p in (ROOT / "collection.mk", ROOT / "engine-overlay" / "collection.mk") if p.is_file())
        with TemporaryDirectory() as tmp:
            for target in ("composite", "manuscript-check"):
                planned = subprocess.run(["make", "--no-print-directory", "-n", "-f", str(fragment), target],
                                         cwd=tmp, check=True, capture_output=True, text=True).stdout
                self.assertIn("BOOKWORKS_PDF_BACKEND=latex", planned)


if __name__ == "__main__":
    unittest.main()
