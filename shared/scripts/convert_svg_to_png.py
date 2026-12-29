#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path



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
        text = svg.read_text(encoding="utf-8")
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
        cmd = [exe, "-font", font, str(font_svg)]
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
    kwargs = {"url": str(svg), "write_to": str(png), "background_color": "white"}
    if width:
        kwargs["output_width"] = width
    cairosvg.svg2png(**kwargs)
    return png.is_file() and png.stat().st_size > 0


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
    failures: list[str] = []
    for name, backend in backends:
        try:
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
        "or CairoSVG. On macOS, the built-in qlmanage converter is also supported."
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
