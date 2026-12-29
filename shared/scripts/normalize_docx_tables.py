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

MINIMUM_COLUMN_WIDTHS = {
    2: 1800,
    3: 1200,
    4: 1000,
    5: 750,
    6: 650,
}
REPAIRED_TABLE_WIDTH = 9360  # 6.5 inches: US Letter with one-inch margins


def balanced_widths(widths: list[int]) -> list[int]:
    """Expand and rebalance a table that contains unusably narrow columns."""
    if len(widths) < 2 or not all(width > 0 for width in widths):
        return widths
    minimum = MINIMUM_COLUMN_WIDTHS.get(len(widths), 600)
    source_total = sum(widths)
    if all(width >= minimum for width in widths):
        return widths
    total = max(source_total, REPAIRED_TABLE_WIDTH)
    if total < minimum * len(widths):
        base, remainder = divmod(total, len(widths))
        return [base + (1 if index < remainder else 0) for index in range(len(widths))]

    result = [round(width * total / source_total) for width in widths]
    result[-1] += total - sum(result)
    deficit = sum(max(0, minimum - width) for width in result)
    if not deficit:
        return result
    # Two-to-four-column prose and authority tables are most legible when a
    # collapsed Pandoc layout is reset to the source documents' equal-column
    # convention. Wider operational grids retain their content-aware ratios.
    if len(widths) <= 4:
        base, remainder = divmod(total, len(widths))
        return [base + (1 if index < remainder else 0) for index in range(len(widths))]
    available = sum(max(0, width - minimum) for width in result)
    if available < deficit:
        return result

    for index, width in enumerate(result):
        if width < minimum:
            result[index] = minimum

    donors = [index for index, width in enumerate(result) if width > minimum]
    removed = 0
    for index in donors[:-1]:
        capacity = result[index] - minimum
        share = min(capacity, round(deficit * capacity / available))
        result[index] -= share
        removed += share
    if donors:
        result[donors[-1]] -= deficit - removed
    return result


def set_width(element: ET.Element, width: int) -> None:
    element.set(W + "w", str(width))
    element.set(W + "type", "dxa")


def normalize_document_xml(content: bytes, *, print_layout: bool = False) -> tuple[bytes, int]:
    root = ET.fromstring(content)
    changed = 0
    if print_layout:
        paragraphs = list(root.iter(W + "p"))
        for i, paragraph in enumerate(paragraphs):
            props = paragraph.find(W + "pPr")
            style = paragraph.find(W + "pPr/" + W + "pStyle")
            if props is None or style is None:
                continue
            figure = style.get(W + "val") == "CaptionedFigure"
            before_map = (i + 1 < len(paragraphs)
                          and paragraphs[i + 1].find(".//" + W + "drawing") is not None
                          and len("".join(paragraph.itertext())) < 750
                          and style.get(W + "val") in ("BodyText", "FirstParagraph"))
            if (figure or before_map) and props.find(W + "keepNext") is None:
                ET.SubElement(props, W + "keepNext")
                changed += 1
    for table in root.iter(W + "tbl"):
        previous = changed
        grid = table.find(W + "tblGrid")
        if grid is None:
            continue
        columns = grid.findall(W + "gridCol")
        try:
            widths = [int(column.get(W + "w", "0")) for column in columns]
        except ValueError:
            continue
        rows = table.findall(W + "tr")
        for index, row in enumerate(rows if print_layout else []):
            # A long narrative row needs to flow onto the next page.
            if not index or sum(len(node.text or "") for node in row.iter(W + "t")) < 600:
                props = row.find(W + "trPr")
                if props is None:
                    props = ET.Element(W + "trPr")
                    row.insert(0, props)
                for flag in (["cantSplit", "tblHeader"] if not index else ["cantSplit"]):
                    if props.find(W + flag) is None:
                        ET.SubElement(props, W + flag)
                        changed += 1
        normalized = balanced_widths(widths)
        if print_layout and sum(normalized) > sum(widths) > 0:
            # Preserve Pandoc's available line width on narrower reference pages.
            normalized = [round(x * sum(widths) / sum(normalized)) for x in normalized]
            normalized[-1] += sum(widths) - sum(normalized)
        if normalized == widths:
            changed = previous + int(changed > previous)
            continue

        for column, width in zip(columns, normalized):
            column.set(W + "w", str(width))

        properties = table.find(W + "tblPr")
        if properties is None:
            properties = ET.Element(W + "tblPr")
            table.insert(0, properties)
        table_width = properties.find(W + "tblW")
        if table_width is None:
            table_width = ET.SubElement(properties, W + "tblW")
        set_width(table_width, sum(normalized))
        layout = properties.find(W + "tblLayout")
        if layout is None:
            layout = ET.SubElement(properties, W + "tblLayout")
        layout.set(W + "type", "fixed")

        for row in table.findall(W + "tr"):
            column_index = 0
            for cell in row.findall(W + "tc"):
                cell_properties = cell.find(W + "tcPr")
                if cell_properties is None:
                    cell_properties = ET.Element(W + "tcPr")
                    cell.insert(0, cell_properties)
                span_element = cell_properties.find(W + "gridSpan")
                span = int(span_element.get(W + "val", "1")) if span_element is not None else 1
                cell_width = sum(normalized[column_index:column_index + span])
                width_element = cell_properties.find(W + "tcW")
                if width_element is None:
                    width_element = ET.SubElement(cell_properties, W + "tcW")
                set_width(width_element, cell_width)
                column_index += span
        changed = previous + 1
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), changed


def normalize_docx_tables(path: Path, *, print_layout: bool = False) -> int:
    with ZipFile(path) as source:
        document_xml, changed = normalize_document_xml(source.read("word/document.xml"), print_layout=print_layout)
        if not changed:
            return 0
        descriptor, temporary_name = tempfile.mkstemp(prefix=path.stem + "-", suffix=".docx", dir=path.parent)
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("docx", type=Path)
    args = parser.parse_args()
    changed = normalize_docx_tables(args.docx)
    print(f"Normalized {changed} table(s) in {args.docx}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
