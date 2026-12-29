#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import argparse
import copy
import subprocess
import tempfile
import zipfile
import xml.etree.ElementTree as ET

from publication_styles import load_style

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
XML_NS = "http://www.w3.org/XML/1998/namespace"

ET.register_namespace("w", W_NS)
ET.register_namespace("r", R_NS)
ET.register_namespace("", PKG_REL_NS)


def w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


def r(tag: str) -> str:
    return f"{{{R_NS}}}{tag}"


def attr(tag: str) -> str:
    return w(tag)


def _child(parent: ET.Element, tag: str) -> ET.Element:
    node = parent.find(w(tag))
    if node is None:
        node = ET.SubElement(parent, w(tag))
    return node


def _remove_children(parent: ET.Element, names: tuple[str, ...]) -> None:
    for name in names:
        node = parent.find(w(name))
        if node is not None:
            parent.remove(node)


def _style_key(value: str) -> str:
    """Normalize a Word style name/id across Pandoc reference-doc variants."""
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def _style_by_name(root: ET.Element) -> dict[str, ET.Element]:
    result: dict[str, ET.Element] = {}
    for style in root.findall(w("style")):
        candidates: list[str] = []
        name = style.find(w("name"))
        if name is not None and name.get(attr("val")):
            candidates.append(str(name.get(attr("val"))))
        style_id = style.get(attr("styleId"))
        if style_id:
            candidates.append(str(style_id))
        for candidate in candidates:
            result.setdefault(_style_key(candidate), style)
    return result


def _get_style(styles: dict[str, ET.Element], name: str) -> ET.Element | None:
    return styles.get(_style_key(name))


def _set_font(
    style: ET.Element,
    *,
    name: str | None = None,
    size: float | None = None,
    color: str | None = None,
    bold: bool | None = None,
    italic: bool | None = None,
) -> None:
    rpr = _child(style, "rPr")
    if name:
        fonts = _child(rpr, "rFonts")
        for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fonts.attrib.pop(attr(key), None)
        for key in ("ascii", "hAnsi", "eastAsia", "cs"):
            fonts.set(attr(key), name)
    if size is not None:
        half_points = str(int(round(float(size) * 2)))
        _child(rpr, "sz").set(attr("val"), half_points)
        _child(rpr, "szCs").set(attr("val"), half_points)
    if color:
        color_node = _child(rpr, "color")
        for key in ("themeColor", "themeShade", "themeTint"):
            color_node.attrib.pop(attr(key), None)
        color_node.set(attr("val"), color.strip().lstrip("#").upper())
    if bold is not None:
        _child(rpr, "b").set(attr("val"), "1" if bold else "0")
        _child(rpr, "bCs").set(attr("val"), "1" if bold else "0")
    if italic is not None:
        _child(rpr, "i").set(attr("val"), "1" if italic else "0")
        _child(rpr, "iCs").set(attr("val"), "1" if italic else "0")


def _set_paragraph_format(
    style: ET.Element,
    *,
    before_pt: float | None = None,
    after_pt: float | None = None,
    line_multiple: float | None = None,
    keep_next: bool | None = None,
    page_break_before: bool | None = None,
) -> ET.Element:
    ppr = _child(style, "pPr")
    if before_pt is not None or after_pt is not None or line_multiple is not None:
        spacing = _child(ppr, "spacing")
        if before_pt is not None:
            spacing.set(attr("before"), str(int(round(before_pt * 20))))
        if after_pt is not None:
            spacing.set(attr("after"), str(int(round(after_pt * 20))))
        if line_multiple is not None:
            spacing.set(attr("line"), str(int(round(240 * line_multiple))))
            spacing.set(attr("lineRule"), "auto")
    if keep_next is not None:
        node = _child(ppr, "keepNext")
        node.set(attr("val"), "1" if keep_next else "0")
    if page_break_before is not None:
        node = _child(ppr, "pageBreakBefore")
        node.set(attr("val"), "1" if page_break_before else "0")
    return ppr


def _set_bottom_border(style: ET.Element, color: str, size: int = 10) -> None:
    ppr = _child(style, "pPr")
    borders = _child(ppr, "pBdr")
    bottom = _child(borders, "bottom")
    bottom.set(attr("val"), "single")
    bottom.set(attr("sz"), str(size))
    bottom.set(attr("space"), "4")
    bottom.set(attr("color"), color.strip().lstrip("#").upper())


def _configure_styles(xml_bytes: bytes, config: dict) -> bytes:
    root = ET.fromstring(xml_bytes)
    styles = _style_by_name(root)
    docx = config.get("docx") or {}
    body_font = str(docx.get("body_font") or "Georgia")
    heading_font = str(docx.get("heading_font") or "Arial")
    display_font = str(docx.get("display_font") or heading_font)
    mono_font = str(docx.get("monospace_font") or "Courier New")
    body_size = float(docx.get("body_size_pt") or 10.5)
    body_color = str(docx.get("body_color") or "2F312D")
    heading_color = str(docx.get("heading_color") or "44533F")
    accent_color = str(docx.get("accent_color") or "7A6747")
    muted_color = str(docx.get("muted_color") or "6B6E66")

    for name in ("Normal", "Body Text", "First Paragraph", "Compact", "Block Text", "Definition"):
        style = _get_style(styles, name)
        if style is not None:
            _set_font(style, name=body_font, size=body_size, color=body_color)
            _set_paragraph_format(style, after_pt=5, line_multiple=1.15)

    title_style = _get_style(styles, "Title")
    if title_style is not None:
        _set_font(
            title_style,
            name=display_font,
            size=float(docx.get("title_size_pt") or 26),
            color=heading_color,
            bold=True,
        )
        _set_paragraph_format(title_style, before_pt=18, after_pt=7)

    subtitle_style = _get_style(styles, "Subtitle")
    if subtitle_style is not None:
        _set_font(
            subtitle_style,
            name=body_font,
            size=float(docx.get("subtitle_size_pt") or 13),
            color=accent_color,
            italic=True,
        )
        _set_paragraph_format(subtitle_style, after_pt=14)

    for name in ("Author", "Date"):
        style = _get_style(styles, name)
        if style is not None:
            _set_font(style, name=heading_font, size=9, color=muted_color)

    heading_sizes = docx.get("heading_sizes_pt") or {}
    for level in range(1, 10):
        style = _get_style(styles, f"Heading {level}")
        if style is None:
            continue
        size = float(heading_sizes.get(level) or heading_sizes.get(str(level)) or max(9.5, 17 - (level * 1.2)))
        color = accent_color if level == 2 else heading_color
        _set_font(style, name=display_font if level == 1 else heading_font, size=size, color=color, bold=True)
        _set_paragraph_format(
            style,
            before_pt=15 if level == 1 else 10,
            after_pt=5 if level <= 2 else 3,
            keep_next=True,
            page_break_before=(level == 1 and bool(docx.get("chapter_page_break", True))),
        )
        if level == 1:
            _set_bottom_border(style, accent_color, size=10)

    for name in ("Caption", "Image Caption", "Table Caption"):
        style = _get_style(styles, name)
        if style is not None:
            _set_font(
                style,
                name=heading_font,
                size=float(docx.get("caption_size_pt") or 8.5),
                color=muted_color,
                italic=(name != "Table Caption"),
            )
            _set_paragraph_format(style, before_pt=3, after_pt=8)

    for style in root.findall(w("style")):
        name_node = style.find(w("name"))
        if (
            style.get(attr("type")) == "character"
            and name_node is not None
            and "Verbatim" in str(name_node.get(attr("val")) or "")
        ):
            _set_font(style, name=mono_font, size=9)

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _configure_document(xml_bytes: bytes, config: dict, header_rid: str | None, footer_rid: str | None) -> bytes:
    root = ET.fromstring(xml_bytes)
    body = root.find(w("body"))
    if body is None:
        raise ValueError("Pandoc reference DOCX is missing word/document.xml body")
    sect = body.find(w("sectPr"))
    if sect is None:
        sect = ET.SubElement(body, w("sectPr"))

    docx = config.get("docx") or {}
    margins = docx.get("margins_in") or {}
    pg_mar = _child(sect, "pgMar")
    for key, default in (("top", 0.78), ("bottom", 0.72), ("left", 0.82), ("right", 0.82)):
        pg_mar.set(attr(key), str(int(round(float(margins.get(key) or default) * 1440))))
    # Reasonable header/footer offsets that remain inside the requested margins.
    pg_mar.set(attr("header"), str(int(round(0.3 * 1440))))
    pg_mar.set(attr("footer"), str(int(round(0.3 * 1440))))

    # Replace any existing references so repeated generation stays deterministic.
    for existing in list(sect):
        if existing.tag in (w("headerReference"), w("footerReference")):
            sect.remove(existing)
    insert_at = 0
    if header_rid:
        node = ET.Element(w("headerReference"), {attr("type"): "default", r("id"): header_rid})
        sect.insert(insert_at, node)
        insert_at += 1
    if footer_rid:
        node = ET.Element(w("footerReference"), {attr("type"): "default", r("id"): footer_rid})
        sect.insert(insert_at, node)

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _next_relationship_id(root: ET.Element) -> str:
    used: set[int] = set()
    for rel in root.findall(f"{{{PKG_REL_NS}}}Relationship"):
        value = rel.get("Id", "")
        if value.startswith("rId"):
            try:
                used.add(int(value[3:]))
            except ValueError:
                pass
    candidate = 1
    while candidate in used:
        candidate += 1
    return f"rId{candidate}"


def _configure_relationships(xml_bytes: bytes, *, want_header: bool, want_footer: bool) -> tuple[bytes, str | None, str | None]:
    root = ET.fromstring(xml_bytes)
    # Remove our known targets if this ever runs on an already styled reference.
    for rel in list(root):
        if rel.get("Target") in ("header1.xml", "footer1.xml"):
            root.remove(rel)

    header_rid = None
    footer_rid = None
    if want_header:
        header_rid = _next_relationship_id(root)
        ET.SubElement(
            root,
            f"{{{PKG_REL_NS}}}Relationship",
            {
                "Id": header_rid,
                "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/header",
                "Target": "header1.xml",
            },
        )
    if want_footer:
        footer_rid = _next_relationship_id(root)
        ET.SubElement(
            root,
            f"{{{PKG_REL_NS}}}Relationship",
            {
                "Id": footer_rid,
                "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer",
                "Target": "footer1.xml",
            },
        )
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), header_rid, footer_rid


def _configure_content_types(xml_bytes: bytes, *, want_header: bool, want_footer: bool) -> bytes:
    root = ET.fromstring(xml_bytes)
    existing = {node.get("PartName") for node in root.findall(f"{{{CT_NS}}}Override")}
    if want_header and "/word/header1.xml" not in existing:
        ET.SubElement(
            root,
            f"{{{CT_NS}}}Override",
            {
                "PartName": "/word/header1.xml",
                "ContentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml",
            },
        )
    if want_footer and "/word/footer1.xml" not in existing:
        ET.SubElement(
            root,
            f"{{{CT_NS}}}Override",
            {
                "PartName": "/word/footer1.xml",
                "ContentType": "application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml",
            },
        )
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _run_properties(font: str, size_pt: float, color: str, *, small_caps: bool = False) -> ET.Element:
    rpr = ET.Element(w("rPr"))
    fonts = ET.SubElement(rpr, w("rFonts"))
    for key in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(attr(key), font)
    ET.SubElement(rpr, w("sz"), {attr("val"): str(int(round(size_pt * 2)))})
    ET.SubElement(rpr, w("szCs"), {attr("val"): str(int(round(size_pt * 2)))})
    ET.SubElement(rpr, w("color"), {attr("val"): color.strip().lstrip("#").upper()})
    if small_caps:
        ET.SubElement(rpr, w("smallCaps"))
    return rpr


def _header_xml(title: str, config: dict) -> bytes:
    docx = config.get("docx") or {}
    root = ET.Element(w("hdr"))
    p = ET.SubElement(root, w("p"))
    ppr = ET.SubElement(p, w("pPr"))
    ET.SubElement(ppr, w("jc"), {attr("val"): "right"})
    run = ET.SubElement(p, w("r"))
    run.append(
        _run_properties(
            str(docx.get("heading_font") or "Arial"),
            7.5,
            str(docx.get("muted_color") or "6B6E66"),
            small_caps=True,
        )
    )
    text = ET.SubElement(run, w("t"))
    text.set(f"{{{XML_NS}}}space", "preserve")
    text.text = title.upper()
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _footer_xml(config: dict) -> bytes:
    docx = config.get("docx") or {}
    root = ET.Element(w("ftr"))
    p = ET.SubElement(root, w("p"))
    ppr = ET.SubElement(p, w("pPr"))
    ET.SubElement(ppr, w("jc"), {attr("val"): "center"})
    run = ET.SubElement(p, w("r"))
    run.append(
        _run_properties(
            str(docx.get("heading_font") or "Arial"),
            8,
            str(docx.get("muted_color") or "6B6E66"),
        )
    )
    ET.SubElement(run, w("fldChar"), {attr("fldCharType"): "begin"})
    instr = ET.SubElement(run, w("instrText"))
    instr.set(f"{{{XML_NS}}}space", "preserve")
    instr.text = " PAGE "
    ET.SubElement(run, w("fldChar"), {attr("fldCharType"): "separate"})
    ET.SubElement(run, w("t")).text = "1"
    ET.SubElement(run, w("fldChar"), {attr("fldCharType"): "end"})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _rewrite_docx(source: Path, output: Path, config: dict, title: str) -> None:
    docx = config.get("docx") or {}
    want_header = bool(docx.get("header_title", True))
    want_footer = bool(docx.get("footer_page_number", True))

    with zipfile.ZipFile(source, "r") as zin:
        members = {info.filename: zin.read(info.filename) for info in zin.infolist()}
        infos = {info.filename: copy.copy(info) for info in zin.infolist()}

    required = ("word/styles.xml", "word/document.xml", "word/_rels/document.xml.rels", "[Content_Types].xml")
    missing = [name for name in required if name not in members]
    if missing:
        raise ValueError(f"Pandoc reference DOCX is missing required part(s): {', '.join(missing)}")

    members["word/styles.xml"] = _configure_styles(members["word/styles.xml"], config)
    relationships, header_rid, footer_rid = _configure_relationships(
        members["word/_rels/document.xml.rels"],
        want_header=want_header,
        want_footer=want_footer,
    )
    members["word/_rels/document.xml.rels"] = relationships
    members["[Content_Types].xml"] = _configure_content_types(
        members["[Content_Types].xml"],
        want_header=want_header,
        want_footer=want_footer,
    )
    members["word/document.xml"] = _configure_document(
        members["word/document.xml"], config, header_rid, footer_rid,
    )
    if want_header:
        members["word/header1.xml"] = _header_xml(title, config)
    if want_footer:
        members["word/footer1.xml"] = _footer_xml(config)

    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        # Keep original order/metadata where possible, then append newly created parts.
        written: set[str] = set()
        for name, info in infos.items():
            if name in members:
                zout.writestr(info, members[name])
                written.add(name)
        for name in sorted(set(members) - written):
            zout.writestr(name, members[name])


def build_reference(style_name: str, title: str, output: Path, pandoc: str = "pandoc", *, config: dict | None = None) -> Path:
    config = config if config is not None else load_style(style_name)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="bookworks-reference-") as temporary:
        source = Path(temporary) / "reference.docx"
        with source.open("wb") as handle:
            subprocess.check_call([pandoc, "--print-default-data-file", "reference.docx"], stdout=handle)
        _rewrite_docx(source, output, config, title)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate a Pandoc-compatible DOCX reference from a BookWorks style")
    parser.add_argument("--style", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--pandoc", default="pandoc")
    args = parser.parse_args()
    path = build_reference(args.style, args.title, args.out, args.pandoc)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
