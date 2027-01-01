#!/usr/bin/env python3
"""Rasterize SVG maps to PNG without silently changing how they look.

rsvg-convert is the reference renderer. The fallbacks used when it is missing do
not all honor SVG transparency: ImageMagick's built-in renderer paints a
`fill-opacity="0.1"` polygon fully opaque, hides the imagery below it and still
exits successfully. A fallback is therefore accepted for a translucent SVG only
after it has composited a small synthetic basemap correctly in this process.
"""
from __future__ import annotations

import argparse
import base64
import copy
import importlib.util
from io import BytesIO
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

SVG_NS = "http://www.w3.org/2000/svg"
SHAPES = {"path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan"}
PAINT = ("fill", "fill-opacity", "stroke", "stroke-opacity")
# Transparency the canary below does not model. No fallback is trusted with it.
UNVERIFIED_ELEMENTS = {"mask", "filter"}
# Largest accepted difference per 8-bit channel between expected and rendered canary pixels.
CANARY_TOLERANCE = 6


class SVGTransparencyError(RuntimeError):
    """A renderer cannot reproduce the transparency this SVG asks for."""


def _local(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def _properties(element: ET.Element) -> dict[str, str]:
    """Presentation attributes, overridden by the style attribute as in CSS."""
    values = {key: value.strip() for key, value in element.attrib.items() if "}" not in key}
    for declaration in values.pop("style", "").split(";"):
        name, separator, value = declaration.partition(":")
        if separator:
            values[name.strip().lower()] = value.replace("!important", "").strip()
    return values


def _opacity(value: str | None) -> float:
    if value is None:
        return 1.0
    try:
        number = float(value[:-1]) / 100 if value.endswith("%") else float(value)
    except ValueError as exc:
        raise SVGTransparencyError(f"unsupported opacity value {value!r}") from exc
    return min(1.0, max(0.0, number))


def _color(value: str) -> tuple[int, int, int, float] | None:
    """Resolve a plain SVG color, or None for paint servers and inherited keywords."""
    from PIL import ImageColor

    match = re.fullmatch(r"rgba?\(([^)]*)\)", value.strip(), re.I)
    if match:
        parts = [part for part in re.split(r"[\s,/]+", match.group(1).strip()) if part]
        if len(parts) not in (3, 4):
            return None
        try:
            red, green, blue = (round(float(part[:-1]) * 2.55) if part.endswith("%") else round(float(part))
                                for part in parts[:3])
        except ValueError:
            return None
        return red, green, blue, _opacity(parts[3]) if len(parts) == 4 else 1.0
    try:
        rgb = ImageColor.getrgb(value.strip())
    except ValueError:
        return None
    return rgb[0], rgb[1], rgb[2], rgb[3] / 255 if len(rgb) == 4 else 1.0


def _transparency_features(root: ET.Element) -> frozenset[str]:
    """Name each way this SVG asks for transparency."""
    found: set[str] = set()
    for element in root.iter():
        name = _local(element)
        if name in UNVERIFIED_ELEMENTS:
            found.add(f"<{name}>")
        if name == "style" and re.search(r"opacity|rgba|hsla|mask|filter|#(?:[0-9a-f]{4}|[0-9a-f]{8})\b",
                                         element.text or "", re.I):
            found.add("<style> transparency")
        values = _properties(element)
        if name == "stop" and _opacity(values.get("stop-opacity")) < 1:
            found.add("stop-opacity")
        for key in ("opacity", "fill-opacity", "stroke-opacity"):
            if _opacity(values.get(key)) < 1:
                found.add(key)
        for key in ("fill", "stroke", "stop-color"):
            value = values.get(key, "")
            if not re.match(r"(?:rgba?|hsla?)\(|#", value, re.I):
                continue
            color = _color(value)
            if value.lower().startswith("hsl") or (color is not None and color[3] < 1):
                found.add(f"{key} color alpha" if key != "stop-color" else "stop-opacity")
    return frozenset(found)


# Each fragment paints red at 25% over a basemap that is yellow on the left and blue on the right.
CANARY_ALPHA = 0.25
CANARY_BAND = 20
CANARY = {
    "fill-opacity": '<rect x="0" y="{y}" width="200" height="20" fill="#ff0000" fill-opacity="0.25"/>',
    "stroke-opacity": '<path d="M 0,{mid} L 200,{mid}" fill="#ff0000" stroke="#ff0000" stroke-width="20" stroke-opacity="0.25"/>',
    "fill color alpha": '<rect x="0" y="{y}" width="200" height="20" fill="rgba(255,0,0,0.25)"/>',
    "stroke color alpha": '<path d="M 0,{mid} L 200,{mid}" fill="#ff0000" stroke="rgba(255,0,0,0.25)" stroke-width="20"/>',
    "opacity": '<g opacity="0.25"><rect x="0" y="{y}" width="200" height="20" fill="#ff0000"/></g>',
}


def _canary_svg(features: list[str]) -> str:
    from PIL import Image

    height = CANARY_BAND * (len(features) + 1)
    basemap = Image.new("RGB", (200, height), (0, 0, 255))
    basemap.paste((255, 255, 0), (0, 0, 100, height))
    data = BytesIO()
    basemap.save(data, "PNG")
    href = "data:image/png;base64," + base64.b64encode(data.getvalue()).decode("ascii")
    bands = "".join(CANARY[feature].format(y=CANARY_BAND * row, mid=CANARY_BAND * row + CANARY_BAND // 2)
                    for row, feature in enumerate(features, start=1))
    return (f'<svg xmlns="{SVG_NS}" width="200" height="{height}" viewBox="0 0 200 {height}">'
            f'<rect width="100%" height="100%" fill="white"/>'
            f'<image x="0" y="0" width="200" height="{height}" preserveAspectRatio="none" href="{href}"/>'
            f'{bands}</svg>')


def _verify_transparency(backend, features: frozenset[str]) -> None:
    """Raise unless the backend composites every requested kind of transparency."""
    from PIL import Image

    unverified = sorted(features - set(CANARY))
    if unverified:
        raise SVGTransparencyError(
            f"cannot confirm that {', '.join(unverified)} would be preserved; install librsvg (rsvg-convert)")
    ordered = sorted(features)
    with tempfile.TemporaryDirectory(prefix="bookworks-svg-canary-") as directory:
        svg, png = Path(directory) / "canary.svg", Path(directory) / "canary.png"
        svg.write_text(_canary_svg(ordered), encoding="utf-8")
        if not backend(svg, png, 200):
            raise SVGTransparencyError("renderer is unavailable")
        with Image.open(png) as image:
            rendered = image.convert("RGBA")
    if rendered.size != (200, CANARY_BAND * (len(ordered) + 1)):
        raise SVGTransparencyError(f"transparency check rendered at {rendered.size!r}")
    for row, feature in enumerate(["basemap", *ordered]):
        for x, below in ((50, (255, 255, 0)), (150, (0, 0, 255))):
            alpha = CANARY_ALPHA if row else 0
            expected = (*(round(alpha * top + (1 - alpha) * base) for top, base in zip((255, 0, 0), below)), 255)
            # Off the stroke's center line, where a zero-area fill may leave a hairline.
            actual = rendered.getpixel((x, CANARY_BAND * row + CANARY_BAND // 4))
            if any(abs(a - b) > CANARY_TOLERANCE for a, b in zip(actual, expected)):
                raise SVGTransparencyError(
                    f"does not preserve SVG transparency ({feature}: expected {expected}, rendered {actual})")


def _explicit_alpha_svg(text: str) -> str:
    """Restate fill and stroke transparency in the one form ImageMagick composites.

    Its built-in renderer ignores fill-opacity and stroke-opacity, and blends a
    translucent stroke wrongly when the same element is filled. An rgba() fill
    followed by a separate rgba() stroke is the same picture and renders correctly.
    """
    root = ET.fromstring(text)
    features = _transparency_features(root)
    if not features:
        return text
    unsupported = sorted(features - {"fill-opacity", "stroke-opacity", "fill color alpha", "stroke color alpha"})
    if unsupported:
        raise SVGTransparencyError(f"cannot represent {', '.join(unsupported)}")
    if any(_local(element) in {"use", "style"} for element in root.iter()):
        raise SVGTransparencyError("cannot resolve transparency through <use> or <style>")

    def restate(element: ET.Element, inherited: dict[str, str]) -> None:
        own = _properties(element)
        effective = {**inherited, **{key: own[key] for key in PAINT if own.get(key, "inherit") != "inherit"}}
        for child in list(element):
            restate(child, effective)
        if _local(element) not in SHAPES:
            for key in ("fill-opacity", "stroke-opacity"):
                _set_property(element, key, None)
            return
        translucent = {}
        for key in ("fill", "stroke"):
            paint = effective[key]
            color = None if paint.lower() == "none" else _color(paint)
            alpha = _opacity(effective[f"{key}-opacity"])
            if paint.lower() != "none" and color is None and alpha < 1:
                raise SVGTransparencyError(f"cannot resolve translucent {key} {paint!r}")
            _set_property(element, f"{key}-opacity", None)
            if color is not None and color[3] * alpha < 1:
                translucent[key] = f"rgba({color[0]},{color[1]},{color[2]},{color[3] * alpha:.6g})"
                _set_property(element, key, translucent[key])
        if "stroke" in translucent and effective["fill"].lower() != "none":
            if len(element) or _local(element) in {"text", "tspan"}:
                raise SVGTransparencyError("cannot separate the fill and translucent stroke of nested or text content")
            outlines.append(element)

    outlines: list[ET.Element] = []
    restate(root, {"fill": "black", "fill-opacity": "1", "stroke": "none", "stroke-opacity": "1"})
    parents = {child: parent for parent in root.iter() for child in parent}
    for element in outlines:
        outline = copy.deepcopy(element)
        outline.attrib.pop("id", None)
        _set_property(outline, "fill", "none")
        _set_property(element, "stroke", "none")
        parent = parents[element]
        parent.insert(list(parent).index(element) + 1, outline)
    ET.register_namespace("", SVG_NS)
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    return ET.tostring(root, encoding="unicode")


def _set_property(element: ET.Element, name: str, value: str | None) -> None:
    """Set or remove one property wherever the element declares it."""
    kept = [part for part in element.attrib.get("style", "").split(";")
            if part.strip() and part.partition(":")[0].strip().lower() != name]
    if "style" in element.attrib:
        element.attrib["style"] = ";".join(kept)
    element.attrib.pop(name, None)
    if value is not None:
        element.attrib[name] = value


def _svg_intrinsic_size(svg: Path) -> tuple[float, float] | None:
    """Return numeric SVG canvas dimensions when the root declares them."""
    try:
        root = ET.fromstring(svg.read_text(encoding="utf-8"))
    except (OSError, ET.ParseError):
        return None

    def number(value: str | None) -> float | None:
        if not value:
            return None
        match = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)", value)
        return float(match.group(1)) if match else None

    width = number(root.get("width"))
    height = number(root.get("height"))
    if width and height and width > 0 and height > 0:
        return width, height
    viewbox = str(root.get("viewBox") or "").replace(",", " ").split()
    if len(viewbox) == 4:
        try:
            vb_width = float(viewbox[2])
            vb_height = float(viewbox[3])
        except ValueError:
            return None
        if vb_width > 0 and vb_height > 0:
            return vb_width, vb_height
    return None


def _png_dimensions(png: Path) -> tuple[int, int] | None:
    """Read PNG IHDR dimensions without adding a Pillow dependency."""
    try:
        header = png.read_bytes()[:24]
    except OSError:
        return None
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        return None
    return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")


def _expected_png_dimensions(svg: Path, width: int | None) -> tuple[int, int] | None:
    intrinsic = _svg_intrinsic_size(svg)
    if intrinsic is None:
        return None
    svg_width, svg_height = intrinsic
    output_width = int(width or round(svg_width))
    output_height = int(round(svg_height * output_width / svg_width))
    return output_width, output_height

def _run_rsvg(svg: Path, png: Path, width: int | None) -> bool:
    exe = shutil.which("rsvg-convert")
    if not exe:
        return False
    cmd = [exe]
    if width:
        cmd += ["-w", str(width)]
    cmd += ["-o", str(png), str(svg)]
    subprocess.check_call(cmd)
    return png.is_file() and png.stat().st_size > 0


def _system_font_file() -> str | None:
    """Return a directly addressable sans-serif font file for ImageMagick."""
    fc_match = shutil.which("fc-match")
    if fc_match:
        try:
            resolved = subprocess.check_output(
                [fc_match, "-f", "%{file}\n", "sans-serif"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).splitlines()
        except (OSError, subprocess.CalledProcessError):
            resolved = []
        for raw in resolved:
            candidate = Path(raw.strip())
            if candidate.is_file():
                return str(candidate)

    preferred = [
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
        Path("/System/Library/Fonts/Helvetica.ttc"),
        Path("/System/Library/Fonts/SFNS.ttf"),
        Path("/Library/Fonts/Arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for candidate in preferred:
        if candidate.is_file():
            return str(candidate)

    if sys.platform == "darwin":
        roots = [
            Path("/System/Library/Fonts/Supplemental"),
            Path("/System/Library/Fonts"),
            Path("/Library/Fonts"),
            Path.home() / "Library/Fonts",
        ]
        for root in roots:
            if not root.is_dir():
                continue
            for suffix in ("*.ttf", "*.otf", "*.ttc"):
                candidate = next((path for path in sorted(root.glob(suffix)) if path.is_file()), None)
                if candidate is not None:
                    return str(candidate)
    return None


def _imagemagick_font(exe: str) -> str | None:
    """Return an ImageMagick font name, or a directly addressable font file."""
    try:
        listing = subprocess.check_output(
            [exe, "-list", "font"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        listing = ""
    names = [
        match.group(1).strip()
        for match in re.finditer(r"^\s*Font:\s*(\S.*?)\s*$", listing, re.MULTILINE)
    ]
    preferred = ("Arial", "Helvetica", "DejaVu-Sans", "Liberation-Sans", "Noto-Sans")
    for prefix in preferred:
        for name in names:
            if name == prefix or name.startswith(prefix + "-"):
                return name
    if names:
        return names[0]
    return _system_font_file()


def _run_imagemagick(svg: Path, png: Path, width: int | None) -> bool:
    exe = shutil.which("magick") or shutil.which("convert")
    if not exe:
        return False
    font = _imagemagick_font(exe)
    if not font:
        # Do not invoke ImageMagick with an unresolved/default font.  On macOS
        # this is the source of the recurring nonfatal RenderFreetype warning.
        return False
    with tempfile.TemporaryDirectory(prefix="bookworks-svg-font-") as td:
        font_svg = Path(td) / svg.name
        text = _explicit_alpha_svg(svg.read_text(encoding="utf-8"))
        if Path(font).is_absolute():
            # Some Homebrew ImageMagick builds have an empty font registry even
            # though macOS system fonts are present.  In that case, remove SVG
            # family declarations so the concrete -font file is inherited.
            text = re.sub(r'\s+font-family="[^"]*"', "", text)
            text = re.sub(r'font-family\s*:\s*[^;"}]+;?', "", text)
        else:
            text = re.sub(r'font-family="[^"]*"', f'font-family="{font}"', text)
            text = re.sub(
                r'font-family\s*:\s*[^;"}]+',
                f'font-family: {font}',
                text,
            )
        font_svg.write_text(text, encoding="utf-8")
        # An unpainted canvas stays transparent, as it does with rsvg-convert.
        cmd = [exe, "-background", "none", "-font", font, str(font_svg)]
        if width:
            cmd += ["-resize", f"{width}x"]
        cmd.append(str(png))
        subprocess.check_call(cmd)
    return png.is_file() and png.stat().st_size > 0


def _run_quicklook(svg: Path, png: Path, width: int | None) -> bool:
    exe = shutil.which("qlmanage")
    if not exe:
        return False
    with tempfile.TemporaryDirectory(prefix="bookworks-svg-") as td:
        out = Path(td)
        size = width or 1600
        subprocess.check_call(
            [exe, "-t", "-s", str(size), "-o", str(out), str(svg)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        candidates = [out / f"{svg.name}.png", out / f"{svg.stem}.png"]
        generated = next((p for p in candidates if p.is_file() and p.stat().st_size > 0), None)
        if not generated:
            generated = next((p for p in out.glob("*.png") if p.stat().st_size > 0), None)
        if not generated:
            return False
        png.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(generated, png)
    return True


def _run_cairosvg(svg: Path, png: Path, width: int | None) -> bool:
    try:
        import cairosvg  # type: ignore
    except ImportError:
        return False
    kwargs = {"url": str(svg), "write_to": str(png)}
    if width:
        kwargs["output_width"] = width
    cairosvg.svg2png(**kwargs)
    return png.is_file() and png.stat().st_size > 0


def _available(name: str) -> bool:
    """Whether a fallback is installed, so an absent one is not reported as unfaithful."""
    if name == "ImageMagick":
        return bool(shutil.which("magick") or shutil.which("convert"))
    if name == "macOS Quick Look":
        return bool(shutil.which("qlmanage"))
    return importlib.util.find_spec("cairosvg") is not None


def convert_svg_to_png(svg: Path, png: Path | None = None, *, width: int | None = None) -> Path:
    svg = Path(svg)
    png = Path(png) if png else svg.with_suffix(".png")
    if not svg.is_file():
        raise FileNotFoundError(svg)
    png.parent.mkdir(parents=True, exist_ok=True)

    # Quick Look is a thumbnail generator, not a deterministic SVG rasterizer.
    # Keep it as a macOS fallback only: it can reframe/crop file-backed map SVGs
    # even when the requested thumbnail size matches the SVG width.
    backends: list[tuple[str, object]] = [
        ("rsvg-convert", _run_rsvg),
        ("ImageMagick", _run_imagemagick),
        ("CairoSVG", _run_cairosvg),
    ]
    if sys.platform == "darwin":
        backends.append(("macOS Quick Look", _run_quicklook))

    expected_size = _expected_png_dimensions(svg, width)
    try:
        root = ET.fromstring(svg.read_text(encoding="utf-8"))
    except ET.ParseError as exc:
        raise RuntimeError(f"Could not rasterize {svg}: not well-formed SVG ({exc})") from exc
    failures: list[str] = []
    features: frozenset[str] | None = None
    for name, backend in backends:
        try:
            if name != "rsvg-convert":
                if features is None:
                    features = _transparency_features(root)
                if features and _available(name):
                    _verify_transparency(backend, features)
            if backend(svg, png, width):
                actual_size = _png_dimensions(png)
                if expected_size is not None and actual_size != expected_size:
                    failures.append(
                        f"{name}: raster canvas {actual_size!r} does not match expected "
                        f"{expected_size!r}"
                    )
                    png.unlink(missing_ok=True)
                    continue
                return png
        except (OSError, subprocess.CalledProcessError, RuntimeError) as exc:
            failures.append(f"{name}: {exc}")
            png.unlink(missing_ok=True)

    detail = "; ".join(failures) if failures else "no supported converter was found"
    raise RuntimeError(
        f"Could not rasterize {svg} to PNG ({detail}). Install librsvg, ImageMagick, "
        "or CairoSVG. On macOS, the built-in qlmanage converter is also supported. "
        "librsvg (rsvg-convert) renders every supported map; a fallback is refused when it "
        "would not preserve the transparency of overlays."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert SVG media to PNG for portable Pandoc builds.")
    parser.add_argument("svg", type=Path)
    parser.add_argument("png", type=Path, nargs="?")
    parser.add_argument("--width", type=int)
    args = parser.parse_args()
    output = convert_svg_to_png(args.svg, args.png, width=args.width)
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
