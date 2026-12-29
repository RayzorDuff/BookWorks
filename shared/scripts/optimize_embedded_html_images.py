"""Reduce oversized base64-embedded HTML images without modifying source assets.

Only photographic, opaque image payloads are re-encoded; diagrams, transparent
graphics and images not improved by compression are left byte-for-byte intact.
"""
from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
import re

from PIL import Image, ImageOps, UnidentifiedImageError

DATA_IMAGE = re.compile(
    rb"data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=]+)",
    re.IGNORECASE,
)
MIN_SOURCE_BYTES = 1_000_000
MAX_DIMENSION = 2200
JPEG_QUALITY = 88


def optimize_image(raw: bytes, media_type: bytes) -> tuple[bytes, bytes]:
    """Return (encoded bytes, media type), or the original if unsafe/not useful."""
    if len(raw) < MIN_SOURCE_BYTES:
        return raw, media_type
    try:
        with Image.open(BytesIO(raw)) as image:
            image.load()
            if image.format not in ("PNG", "JPEG", "WEBP"):
                return raw, media_type
            if "A" in image.getbands():
                alpha = image.getchannel("A")
                if alpha.getextrema() != (255, 255):
                    return raw, media_type
            if image.info.get("transparency") is not None:
                return raw, media_type
            # Preserve illustrations with limited palettes, line work and labels.
            rgb = ImageOps.exif_transpose(image).convert("RGB")
            if rgb.getcolors(maxcolors=16384) is not None:
                return raw, media_type
            if max(rgb.size) > MAX_DIMENSION:
                rgb.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.Resampling.LANCZOS)
            output = BytesIO()
            rgb.save(output, format="JPEG", quality=JPEG_QUALITY,
                     optimize=True, progressive=True, subsampling=0)
            candidate = output.getvalue()
            # Recompression must save at least 25%, or retain the exact original.
            if len(candidate) >= len(raw) * 0.75:
                return raw, media_type
            return candidate, b"jpeg"
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return raw, media_type


def optimize_html(path: Path) -> dict[str, int]:
    content = path.read_bytes()
    replacements = 0
    old_payload = 0
    new_payload = 0
    cache: dict[bytes, bytes] = {}

    def replace(match: re.Match[bytes]) -> bytes:
        nonlocal replacements, old_payload, new_payload
        original = match.group(0)
        if original in cache:
            return cache[original]
        try:
            raw = base64.b64decode(match.group(2), validate=True)
            optimized, media_type = optimize_image(raw, match.group(1))
            if optimized == raw:
                cache[original] = original
                return original
            result = b"data:image/" + media_type + b";base64," + base64.b64encode(optimized)
            cache[original] = result
            replacements += 1
            old_payload += len(original)
            new_payload += len(result)
            return result
        except (ValueError, base64.binascii.Error):
            cache[original] = original
            return original

    updated = DATA_IMAGE.sub(replace, content)
    if updated != content:
        path.write_bytes(updated)
    return {
        "optimized_images": replacements,
        "saved_bytes": len(content) - len(updated),
        "original_embedded_bytes": old_payload,
        "optimized_embedded_bytes": new_payload,
    }


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path)
    args = parser.parse_args()
    print(optimize_html(args.html))
