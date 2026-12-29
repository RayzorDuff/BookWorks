from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
import random
import tempfile
import unittest

from PIL import Image

from shared.scripts.optimize_embedded_html_images import optimize_html, optimize_image


def make_image(*, alpha: bool = False) -> bytes:
    # Generate an opaque photographic-like texture with sufficient entropy to
    # exercise image conversion while retaining high JPEG compressibility.
    rng = random.Random(1701)
    image = Image.new("RGBA" if alpha else "RGB", (1100, 900))
    pixels = []
    for y in range(900):
        for x in range(1100):
            variation = rng.randrange(36)
            if alpha:
                pixels.append((x % 256, y % 256, variation, 128))
            else:
                pixels.append(((x // 5 + variation) % 256,
                               (y // 5 + variation) % 256,
                               (x // 9 + y // 9 + variation) % 256))
    image.putdata(pixels)
    dest = BytesIO()
    image.save(dest, format="PNG")
    return dest.getvalue()


class EmbeddedHtmlImageTests(unittest.TestCase):
    def test_opaque_photographic_png_shrinks_and_remains_decodable(self):
        original = make_image()
        self.assertGreater(len(original), 1_000_000)
        result, media = optimize_image(original, b"png")
        self.assertEqual(media, b"jpeg")
        self.assertLess(len(result), len(original) * 0.75)
        with Image.open(BytesIO(result)) as image:
            self.assertEqual(image.size, (1100, 900))

    def test_transparent_image_is_preserved_exactly(self):
        original = make_image(alpha=True)
        self.assertEqual(optimize_image(original, b"png"), (original, b"png"))

    def test_html_embedded_payload_remains_standalone(self):
        original = make_image()
        body = b"<html><img src=\"data:image/png;base64," + base64.b64encode(original) + b"\"></html>"
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sample.html"
            path.write_bytes(body)
            result = optimize_html(path)
            self.assertEqual(result["optimized_images"], 1)
            self.assertGreater(result["saved_bytes"], 0)
            updated = path.read_bytes()
            self.assertIn(b"data:image/jpeg;base64,", updated)
            self.assertNotIn(b"data:image/png;base64,", updated)
            self.assertEqual(optimize_html(path)["optimized_images"], 0)


if __name__ == "__main__":
    unittest.main()
