"""Compile a Canva-authored BookWorks style specification into runtime DOCX/CSS settings.

The source spec is kept in BookWorksSources, not in the Git repository.
The design master remains editable in Canva. No network access in builds.
"""
from __future__ import annotations
import re
from pathlib import Path
import yaml

REQUIRED = {"id", "colors", "typography", "page"}
HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
NAME = re.compile(r"^[a-z][a-z0-9-]{1,63}$")

def compile_spec(spec: dict) -> tuple[dict, str]:
    if not isinstance(spec, dict) or not REQUIRED.issubset(spec):
        raise ValueError("Canva style spec requires id, colors, typography, page")
    name = str(spec["id"])
    if not NAME.fullmatch(name):
        raise ValueError("Invalid Canva style ID")
    colors = spec["colors"]
    for key in ("paper", "ink", "heading", "accent", "muted", "table_header"):
        if not HEX.fullmatch(str(colors.get(key, ""))):
            raise ValueError(f"Invalid or missing color {key}; use #RRGGBB")
    fonts = spec["typography"]
    for key in ("body", "heading", "display"):
        if not isinstance(fonts.get(key), str) or not fonts[key].strip() or len(fonts[key]) > 90:
            raise ValueError(f"Missing or invalid typography.{key}")
    body_pt = float(fonts["body_pt"])
    headings = fonts["headings_pt"]
    margins = spec["page"]["margins_in"]
    if not (7 <= body_pt <= 20):
        raise ValueError("Body size must be 7..20 pt")
    for k in ("top", "bottom", "left", "right"):
        if not (0.3 <= float(margins[k]) <= 2):
            raise ValueError(f"Invalid {k} margin")
    hs = {int(k): float(v) for k, v in headings.items()}
    if not {1, 2, 3}.issubset(hs) or any(not 8 <= v <= 48 for v in hs.values()):
        raise ValueError("Heading sizes must include 1,2,3 and be 8..48 pt")
    plain = {k: colors[k].lstrip("#").upper() for k in colors}
    config = {
        "id": name, "description": "Compiled from Canva design specification",
        "docx": {
            "body_font": fonts["body"], "heading_font": fonts["heading"],
            "display_font": fonts["display"], "body_size_pt": body_pt,
            "body_color": plain["ink"], "heading_color": plain["heading"],
            "accent_color": plain["accent"], "muted_color": plain["muted"],
            "margins_in": {k: float(margins[k]) for k in ("top", "bottom", "left", "right")},
            "heading_sizes_pt": hs, "title_size_pt": float(fonts.get("title_pt", 30)),
            "caption_size_pt": float(fonts.get("caption_pt", 8.5)),
            "chapter_page_break": bool(spec["page"].get("chapter_page_break", True)),
            "header_title": bool(spec["page"].get("header_title", True)),
            "footer_page_number": bool(spec["page"].get("footer_page_number", True)),
            "toc": True,
        },
        "pdf": {"source": "docx"},
    }
    selectors = ["body", "h1", "h2", "h3", "table", "th", "blockquote", "figcaption"]
    css = f"""/* Auto-generated from Canva specification: {name}; do not edit. */
:root {{ --paper: {colors['paper']}; --ink: {colors['ink']}; --heading: {colors['heading']};
--accent: {colors['accent']}; --muted: {colors['muted']}; --table-header: {colors['table_header']}; }}
body {{background:var(--paper);color:var(--ink);font-family:{_css_string(fonts['body'])},Arial,sans-serif;font-size:{body_pt}pt;line-height:1.45;}}
h1,h2,h3,h4 {{ color:var(--heading); }}
h1 {{font-family:{_css_string(fonts['display'])},Georgia,serif;font-size:{hs[1]}pt;}}
h2 {{font-family:{_css_string(fonts['heading'])},Arial,sans-serif;font-size:{hs[2]}pt;}}
h3 {{font-family:{_css_string(fonts['heading'])},Arial,sans-serif;font-size:{hs[3]}pt;}}
table {{border-collapse:collapse;width:100%;}} th {{background:var(--table-header);}} th,td {{padding:.1in;border-bottom:1px solid var(--muted);}}
blockquote {{border-left:3px solid var(--accent);padding-left:.2in;color:var(--muted);}}
figcaption,.caption {{font-size:{float(fonts.get('caption_pt',8.5))}pt;color:var(--muted);}}
@media print {{@page {{size:letter;margin:{margins['top']}in {margins['right']}in {margins['bottom']}in {margins['left']}in;}}
body {{background:white;}} h1 {{break-before:page;}} }}
"""
    return config, css

def _css_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'

def load_spec(path: Path) -> tuple[dict, str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return compile_spec(data)
