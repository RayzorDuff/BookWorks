"""Convert Canva Design Editing API element snapshots into a BookWorks style specification.

A Canva-side app exports JSON consisting of page/background and text roles.
This module does not guess visual styling from PDFs or screenshots.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import yaml
from canva_style_spec import compile_spec

ROLES = ("body", "heading1", "heading2", "heading3", "title", "caption")
COLOR_NAMES = ("paper", "ink", "heading", "accent", "muted", "table_header")

def normalized_color(value):
    if not isinstance(value, str) or not len(value) == 7 or not value.startswith("#"):
        raise ValueError("Expected six-digit Canva color")
    int(value[1:], 16)
    return value.upper()

def to_spec(snapshot):
    if snapshot.get("schema") != "bookworks-canva-elements-v1":
        raise ValueError("Unknown Canva export schema")
    style_id = snapshot["style_id"]
    palette = snapshot["palette"]
    colors = {k: normalized_color(palette[k]) for k in COLOR_NAMES}
    role_elements = {}
    for element in snapshot["elements"]:
        role = element.get("role")
        if role not in ROLES:
            continue
        if role in role_elements:
            raise ValueError("Duplicate Canva role " + role)
        if not all(k in element for k in ("font_family", "font_size", "color")):
            raise ValueError("Missing font information for role " + role)
        role_elements[role] = element
    required = ("body", "heading1", "heading2", "heading3")
    missing = [r for r in required if r not in role_elements]
    if missing:
        raise ValueError("Canva export missing semantic roles: " + ", ".join(missing))
    for role in required:
        normalized_color(role_elements[role]["color"])
    body = role_elements["body"]
    heading = role_elements["heading2"]
    first = role_elements["heading1"]
    page = snapshot["page"]
    spec = {
        "id": style_id,
        "colors": colors,
        "typography": {
            "body": body["font_family"],
            "heading": heading["font_family"],
            "display": first["font_family"],
            "body_pt": body["font_size"],
            "title_pt": role_elements.get("title", first)["font_size"],
            "caption_pt": role_elements.get("caption", body)["font_size"],
            "headings_pt": {i: role_elements["heading"+str(i)]["font_size"] for i in (1,2,3)},
        },
        "page": {
            "margins_in": page["margins_in"],
            "chapter_page_break": page.get("chapter_page_break", True),
            "header_title": page.get("header_title", True),
            "footer_page_number": page.get("footer_page_number", True),
        },
    }
    compile_spec(spec)
    return spec

def main():
    parser = argparse.ArgumentParser(description="Import visual Canva text style properties")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    spec = to_spec(json.loads(args.input.read_text(encoding="utf-8")))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    temp = args.out.with_suffix(".tmp")
    temp.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    temp.replace(args.out)
    print("Imported Canva editable style snapshot:", args.out)

if __name__ == "__main__":
    main()
