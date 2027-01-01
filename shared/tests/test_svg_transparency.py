"""Map rasterization keeps overlays translucent on every host, or fails (#12).

Everything here is synthetic: an invented two-color basemap and one polygon.
"""
from __future__ import annotations

import base64
import importlib.util
from io import BytesIO
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared" / "scripts"))
import convert_svg_to_png as module  # noqa: E402
import generate_property_parcel_context_maps as maps  # noqa: E402

MAGICK = shutil.which("magick") or shutil.which("convert")
YELLOW, BLUE = (255, 255, 0), (0, 0, 255)
TOLERANCE = 6


def basemap_href(size=(200, 100)) -> str:
    image = Image.new("RGB", size, BLUE)
    image.paste(YELLOW, (0, 0, size[0] // 2, size[1]))
    data = BytesIO()
    image.save(data, "PNG")
    return "data:image/png;base64," + base64.b64encode(data.getvalue()).decode("ascii")


def over(color, alpha, below):
    return tuple(round(alpha * top + (1 - alpha) * base) for top, base in zip(color, below))


def svg(body: str, *, basemap: bool = True) -> str:
    image = f'<image width="200" height="100" href="{basemap_href()}"/>' if basemap else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100" viewBox="0 0 200 100">{image}{body}</svg>'


class TransparencyCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)

    def only(self, *names):
        """Hide every renderer except the named executables and modules."""
        which, find_spec = shutil.which, importlib.util.find_spec
        executables = {"rsvg-convert", "magick", "convert", "qlmanage"}
        for patch in (
            mock.patch.object(module.shutil, "which", lambda n, *a, **k: None if n in executables - set(names) else which(n, *a, **k)),
            mock.patch.object(module.importlib.util, "find_spec", lambda n, *a: None if n == "cairosvg" and n not in names else find_spec(n, *a)),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        if "cairosvg" not in names:
            hidden = mock.patch.dict(sys.modules, {"cairosvg": None})
            hidden.start()
            self.addCleanup(hidden.stop)

    def render(self, text: str, width: int | None = None) -> Image.Image:
        source = self.tmp / "map.svg"
        source.write_text(text, encoding="utf-8")
        with Image.open(module.convert_svg_to_png(source, width=width)) as image:
            return image.convert("RGBA")

    def assertPixel(self, image, point, expected):
        actual = image.getpixel(point)
        expected = expected if len(expected) == 4 else (*expected, 255)
        self.assertTrue(all(abs(a - b) <= TOLERANCE for a, b in zip(actual, expected)),
                        f"{point}: expected {expected}, rendered {actual}")

    def check_map(self, image):
        """Outside, outline and interior of the parcel polygon over both halves of the basemap."""
        for x, below in ((50, YELLOW), (150, BLUE)):
            self.assertPixel(image, (x, 5), below)
            self.assertPixel(image, (x, 50), over((255, 0, 0), .25, below))
            self.assertPixel(image, (x, 15), over((255, 255, 255), .5, below))


PARCEL = ('<path d="M 20,20 L 180,20 L 180,80 L 20,80 Z" fill="#ff0000" fill-opacity="0.25" '
          'stroke="white" stroke-opacity="0.5" stroke-width="20" fill-rule="evenodd"/>')


class RendererParityTests(TransparencyCase):
    """The same picture must come from the normal renderer and from each fallback."""

    @unittest.skipUnless(shutil.which("rsvg-convert"), "rsvg-convert is not installed")
    def test_reference_renderer(self):
        self.only("rsvg-convert")
        self.check_map(self.render(svg(PARCEL)))

    @unittest.skipUnless(MAGICK, "ImageMagick is not installed")
    def test_imagemagick_fallback(self):
        self.only("magick", "convert")
        self.check_map(self.render(svg(PARCEL)))

    @unittest.skipUnless(importlib.util.find_spec("cairosvg"), "CairoSVG is not installed")
    def test_cairosvg_fallback(self):
        self.only("cairosvg")
        self.check_map(self.render(svg(PARCEL)))

    @unittest.skipUnless(MAGICK, "ImageMagick is not installed")
    def test_imagemagick_accepts_every_spelling_of_the_same_alpha(self):
        self.only("magick", "convert")
        box = 'd="M 20,20 L 180,20 L 180,80 L 20,80 Z"'
        for body in (f'<path {box} fill="rgba(255,0,0,0.25)"/>',
                     f'<path {box} fill="#ff000040"/>',
                     f'<path {box} style="fill:#f00; fill-opacity:25%"/>',
                     f'<path {box} fill="blue" style="fill:red;fill-opacity:.25"/>',
                     f'<g fill="red" fill-opacity="0.25"><path {box}/></g>',
                     f'<path {box} fill="rgba(255,0,0,0.5)" fill-opacity="0.5"/>'):
            with self.subTest(body):
                image = self.render(svg(body))
                self.assertPixel(image, (50, 50), over((255, 0, 0), .25, YELLOW))
                self.assertPixel(image, (150, 50), over((255, 0, 0), .25, BLUE))

    @unittest.skipUnless(MAGICK, "ImageMagick is not installed")
    def test_unpainted_canvas_keeps_its_alpha_channel(self):
        self.only("magick", "convert")
        image = self.render(svg('<rect x="20" y="20" width="160" height="60" fill="red" fill-opacity="0.25"/>',
                                basemap=False))
        self.assertPixel(image, (5, 5), (0, 0, 0, 0))
        self.assertPixel(image, (50, 50), (255, 0, 0, 64))

    def test_generated_parcel_map_shows_its_imagery(self):
        """The engine's own map SVG, through whichever renderer this host has."""
        if not (MAGICK or shutil.which("rsvg-convert")):
            self.skipTest("no SVG renderer is installed")
        ring = [(-.001, -.0005), (.001, -.0005), (.001, .0005), (-.001, .0005), (-.001, -.0005)]
        xs, ys = zip(*(maps.web_mercator(*point) for point in ring))
        extent = (min(xs) * 2, min(ys) * 2, max(xs) * 2, max(ys) * 2)
        text = maps.render_svg(title="Invented parcel", subtitle="Example", navigation_text="None",
                               rings=[ring], extent=extent, imagery_href=basemap_href((400, 200)),
                               reference_hrefs=[], width_px=400, map_height_px=200, attribution="Synthetic")
        image = self.render(text, width=400)
        # Two stacked 10% fills of #ffe66d; sampled away from the outline and labels.
        for x, below in ((150, YELLOW), (250, BLUE)):
            expected = over((255, 230, 109), .10, over((255, 230, 109), .10, below))
            self.assertPixel(image, (x, 242), expected)


class FallbackRefusalTests(TransparencyCase):
    """A renderer that loses transparency is reported, never silently accepted."""

    def opaque_backend(self, source, png, width):
        """Mimics the defect: a valid PNG of the right size with an opaque polygon."""
        intrinsic = module._expected_png_dimensions(source, width)
        Image.new("RGB", intrinsic, (255, 0, 0)).save(png)
        return True

    def test_opaque_rendering_is_a_clear_failure_and_leaves_no_png(self):
        self.only("convert")
        with mock.patch.object(module, "_run_imagemagick", self.opaque_backend), \
                mock.patch.object(module, "_available", lambda name: name == "ImageMagick"):
            with self.assertRaisesRegex(RuntimeError, "does not preserve SVG transparency.*rsvg-convert"):
                self.render(svg(PARCEL))
        self.assertFalse((self.tmp / "map.png").exists())

    def test_opaque_svg_does_not_need_the_check(self):
        self.only("convert")
        with mock.patch.object(module, "_run_imagemagick", self.opaque_backend):
            self.render(svg('<rect width="200" height="100" fill="red" fill-opacity="1"/>'))

    def test_next_fallback_is_tried_after_an_unfaithful_one(self):
        def faithful(source, png, width):
            Image.new("RGB", (200, 100), (1, 2, 3)).save(png)
            return True

        self.only()
        real = module._verify_transparency
        with mock.patch.object(module, "_run_imagemagick", self.opaque_backend), \
                mock.patch.object(module, "_run_cairosvg", faithful), \
                mock.patch.object(module, "_available", lambda name: True), \
                mock.patch.object(module, "_verify_transparency",
                                  lambda backend, features: None if backend is faithful else real(backend, features)):
            self.assertPixel(self.render(svg(PARCEL)), (50, 50), (1, 2, 3))

    def test_constructs_no_fallback_is_checked_for_are_refused(self):
        self.only("magick", "convert")
        box = '<rect width="200" height="100" fill="red"/>'
        for body in (f'<mask id="m">{box}</mask><g mask="url(#m)">{box}</g>',
                     f'<style>.p {{ fill-opacity: .2 }}</style><g class="p">{box}</g>',
                     '<linearGradient id="g"><stop offset="0" stop-color="red" stop-opacity=".2"/></linearGradient>'
                     '<rect width="200" height="100" fill="url(#g)"/>'):
            with self.subTest(body), mock.patch.object(module, "_available", lambda name: name == "ImageMagick"):
                with self.assertRaisesRegex(RuntimeError, "cannot confirm"):
                    self.render(svg(body))

    @unittest.skipUnless(MAGICK, "ImageMagick is not installed")
    def test_group_opacity_is_refused_by_imagemagick(self):
        self.only("magick", "convert")
        with self.assertRaisesRegex(RuntimeError, "ImageMagick: cannot represent opacity"):
            self.render(svg('<g opacity="0.25"><rect width="200" height="100" fill="red"/></g>'))

    def test_no_renderer_and_malformed_input_are_reported(self):
        self.only()
        with self.assertRaisesRegex(RuntimeError, "no supported converter was found"):
            self.render(svg(PARCEL))
        with self.assertRaisesRegex(RuntimeError, "not well-formed"):
            self.render("<svg")


if __name__ == "__main__":
    unittest.main()
