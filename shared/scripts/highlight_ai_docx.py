#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import argparse
import os
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{W_NS}}}"
ET.register_namespace("w", W_NS)
STYLE_NAME = "AI Assisted Prose"
INLINE_STYLE_NAME = "AI Assisted Inline"
FILL = "FFF2CC"


def find_style_ids(styles_xml: bytes) -> dict[str, str]:
    root = ET.fromstring(styles_xml)
    style_ids = {}
    for style in root.findall(W + "style"):
        name = style.find(W + "name")
        if name is not None and name.get(W + "val") in {STYLE_NAME, INLINE_STYLE_NAME}:
            style_ids[name.get(W + "val")] = style.get(W + "styleId")
    return style_ids


def set_shading(properties: ET.Element) -> None:
    shading = properties.find(W + "shd")
    if shading is None:
        shading = ET.SubElement(properties, W + "shd")
    shading.set(W + "val", "clear")
    shading.set(W + "color", "auto")
    shading.set(W + "fill", FILL)


def set_text_highlight(properties: ET.Element) -> None:
    """Apply glyph-level highlighting without run-edge spacing artifacts."""
    shading = properties.find(W + "shd")
    if shading is not None:
        properties.remove(shading)
    highlight = properties.find(W + "highlight")
    if highlight is None:
        highlight = ET.SubElement(properties, W + "highlight")
    highlight.set(W + "val", "yellow")


def highlight_document_xml(
    document_xml: bytes, paragraph_style_id: str | None, inline_style_id: str | None
) -> tuple[bytes, int]:
    root = ET.fromstring(document_xml)
    changed = 0
    for paragraph in root.iter(W + "p"):
        properties = paragraph.find(W + "pPr")
        if properties is None:
            continue
        paragraph_style = properties.find(W + "pStyle")
        if paragraph_style is not None and paragraph_style.get(W + "val") == paragraph_style_id:
            set_shading(properties)
            changed += 1
        if inline_style_id is None:
            continue
        for run in paragraph.iter(W + "r"):
            run_properties = run.find(W + "rPr")
            if run_properties is None:
                continue
            run_style = run_properties.find(W + "rStyle")
            if run_style is not None and run_style.get(W + "val") == inline_style_id:
                set_text_highlight(run_properties)
                changed += 1
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), changed


def highlight_ai_paragraphs(path: Path) -> int:
    with ZipFile(path) as source:
        style_ids = find_style_ids(source.read("word/styles.xml"))
        if not style_ids:
            return 0
        document_xml, changed = highlight_document_xml(
            source.read("word/document.xml"),
            style_ids.get(STYLE_NAME),
            style_ids.get(INLINE_STYLE_NAME),
        )
        if not changed:
            return 0
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=path.stem + "-", suffix=".docx", dir=path.parent
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            with ZipFile(temporary, "w", ZIP_DEFLATED) as target:
                for item in source.infolist():
                    payload = document_xml if item.filename == "word/document.xml" else source.read(item.filename)
                    target.writestr(item, payload)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return changed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("docx", type=Path)
    arguments = parser.parse_args()
    print(f"Highlighted {highlight_ai_paragraphs(arguments.docx)} AI-assisted marking(s)")
