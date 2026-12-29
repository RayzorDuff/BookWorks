#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import argparse
import html
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
W = f"{{{W_NS}}}"
R = f"{{{R_NS}}}"
REL = f"{{{REL_NS}}}"
CT = f"{{{CT_NS}}}"
ET.register_namespace("w", W_NS)
ET.register_namespace("r", R_NS)
ET.register_namespace("", REL_NS)

FOOTER_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer"
FOOTER_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"
def identity_text(title: str, version: str, build_date: str) -> str:
    return f"{title} | Built {build_date} | v{version}"


def _paragraph_text(paragraph: ET.Element) -> str:
    return "".join(node.text or "" for node in paragraph.findall(f".//{W}t"))


def _paragraph(style: str | None, text: str, *, alignment: str | None = None, size_half_points: int | None = None) -> ET.Element:
    paragraph = ET.Element(W + "p")
    properties = ET.SubElement(paragraph, W + "pPr")
    if style:
        ET.SubElement(properties, W + "pStyle", {W + "val": style})
    if alignment:
        ET.SubElement(properties, W + "jc", {W + "val": alignment})
    run = ET.SubElement(paragraph, W + "r")
    if size_half_points:
        run_properties = ET.SubElement(run, W + "rPr")
        ET.SubElement(run_properties, W + "sz", {W + "val": str(size_half_points)})
        ET.SubElement(run_properties, W + "szCs", {W + "val": str(size_half_points)})
        ET.SubElement(run_properties, W + "color", {W + "val": "666666"})
    text_node = ET.SubElement(run, W + "t")
    text_node.text = text
    return paragraph


def _publication_footer_paragraph(title: str, version: str, build_date: str, *, include_build_identity: bool = True) -> ET.Element:
    """One compact footer line: title | page | build/version metadata."""
    paragraph = ET.Element(W + "p")
    properties = ET.SubElement(paragraph, W + "pPr")
    ET.SubElement(properties, W + "pStyle", {W + "val": "Footer"})
    tabs = ET.SubElement(properties, W + "tabs")
    # Standard 6.5-inch content width. These tab stops keep the title left,
    # page number centered, and build/version metadata right aligned.
    ET.SubElement(tabs, W + "tab", {W + "val": "center", W + "pos": "4680"})
    ET.SubElement(tabs, W + "tab", {W + "val": "right", W + "pos": "9360"})

    def add_text(value: str) -> None:
        run = ET.SubElement(paragraph, W + "r")
        props = ET.SubElement(run, W + "rPr")
        ET.SubElement(props, W + "sz", {W + "val": "14"})
        ET.SubElement(props, W + "szCs", {W + "val": "14"})
        ET.SubElement(props, W + "color", {W + "val": "666666"})
        text_node = ET.SubElement(run, W + "t")
        text_node.text = value

    def add_tab() -> None:
        run = ET.SubElement(paragraph, W + "r")
        ET.SubElement(run, W + "tab")

    add_text(title)
    add_tab()
    field_run = ET.SubElement(paragraph, W + "r")
    field_props = ET.SubElement(field_run, W + "rPr")
    ET.SubElement(field_props, W + "sz", {W + "val": "14"})
    ET.SubElement(field_props, W + "szCs", {W + "val": "14"})
    ET.SubElement(field_props, W + "color", {W + "val": "666666"})
    ET.SubElement(field_run, W + "fldChar", {W + "fldCharType": "begin"})
    ET.SubElement(field_run, W + "instrText", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"}).text = " PAGE "
    ET.SubElement(field_run, W + "fldChar", {W + "fldCharType": "separate"})
    ET.SubElement(field_run, W + "t").text = "1"
    ET.SubElement(field_run, W + "fldChar", {W + "fldCharType": "end"})
    if include_build_identity:
        add_tab()
        add_text(f"Built {build_date} | v{version}")
    return paragraph


def _next_relationship_id(rels_root: ET.Element) -> str:
    used = []
    for rel in rels_root.findall(REL + "Relationship"):
        match = re.fullmatch(r"rId(\d+)", rel.get("Id", ""))
        if match:
            used.append(int(match.group(1)))
    return f"rId{max(used, default=0) + 1}"


def _next_footer_name(names: set[str]) -> str:
    numbers = []
    for name in names:
        match = re.fullmatch(r"word/footer(\d+)\.xml", name)
        if match:
            numbers.append(int(match.group(1)))
    return f"footer{max(numbers, default=0) + 1}.xml"


def _ensure_footer_part(files: dict[str, bytes], document_root: ET.Element) -> str:
    rels_name = "word/_rels/document.xml.rels"
    rels_root = ET.fromstring(files[rels_name])
    rel_by_id = {rel.get("Id"): rel for rel in rels_root.findall(REL + "Relationship")}

    sections = document_root.findall(f".//{W}sectPr")
    if not sections:
        raise RuntimeError("DOCX has no section properties; cannot attach publication footer")

    footer_rid = None
    for section in sections:
        ref = section.find(W + "footerReference")
        if ref is not None:
            footer_rid = ref.get(R + "id")
            if footer_rid:
                break

    if footer_rid and footer_rid in rel_by_id:
        target = rel_by_id[footer_rid].get("Target")
        if target:
            return "word/" + target.lstrip("/")

    footer_name = _next_footer_name(set(files))
    footer_rid = _next_relationship_id(rels_root)
    ET.SubElement(
        rels_root,
        REL + "Relationship",
        {"Id": footer_rid, "Type": FOOTER_REL_TYPE, "Target": footer_name},
    )
    ET.register_namespace("", REL_NS)
    files[rels_name] = ET.tostring(rels_root, encoding="utf-8", xml_declaration=True)

    for section in sections:
        ref = ET.Element(W + "footerReference", {W + "type": "default", R + "id": footer_rid})
        section.insert(0, ref)

    types_name = "[Content_Types].xml"
    types_root = ET.fromstring(files[types_name])
    part_name = f"/word/{footer_name}"
    if not any(node.get("PartName") == part_name for node in types_root.findall(CT + "Override")):
        ET.SubElement(
            types_root,
            CT + "Override",
            {"PartName": part_name, "ContentType": FOOTER_CONTENT_TYPE},
        )
    ET.register_namespace("", CT_NS)
    files[types_name] = ET.tostring(types_root, encoding="utf-8", xml_declaration=True)
    ET.register_namespace("", REL_NS)

    footer_root = ET.Element(W + "ftr")
    files[f"word/{footer_name}"] = ET.tostring(footer_root, encoding="utf-8", xml_declaration=True)
    return f"word/{footer_name}"


def stamp_docx(path: Path, *, title: str, version: str, build_date: str, include_build_identity: bool = True) -> None:
    with ZipFile(path, "r") as archive:
        infos = archive.infolist()
        files = {info.filename: archive.read(info.filename) for info in infos}

    document_name = "word/document.xml"
    document_root = ET.fromstring(files[document_name])
    body = document_root.find(W + "body")
    if body is None:
        raise RuntimeError("DOCX document.xml has no body")

    if include_build_identity:
        version_line = f"Version {version}"
        paragraphs = list(body.findall(W + "p"))
        if not any(_paragraph_text(p).strip() == version_line for p in paragraphs):
            date_index = None
            for index, paragraph in enumerate(list(body)):
                if paragraph.tag != W + "p":
                    continue
                style = paragraph.find(f"{W}pPr/{W}pStyle")
                if style is not None and style.get(W + "val", "").casefold() == "date":
                    date_index = index
                    break
            insertion = _paragraph("Date", version_line)
            if date_index is None:
                body.insert(0, insertion)
            else:
                body.insert(date_index + 1, insertion)

    footer_part = _ensure_footer_part(files, document_root)
    footer_root = ET.fromstring(files[footer_part])

    for paragraph in list(footer_root.findall(W + "p")):
        if "Built " in _paragraph_text(paragraph) and "| v" in _paragraph_text(paragraph):
            footer_root.remove(paragraph)

    # For a default Pandoc DOCX there is no footer, so use a single compact
    # three-part line. If a theme already supplied a page-number footer, keep
    # that theme content and append only the publication identity line.
    page_field_present = any(
        "PAGE" in (node.text or "") for node in footer_root.findall(f".//{W}instrText")
    )
    if page_field_present:
        if include_build_identity:
            footer_root.append(
                _paragraph(
                    "Footer",
                    identity_text(title, version, build_date),
                    alignment="right",
                    size_half_points=14,
                )
            )
    else:
        footer_root.append(_publication_footer_paragraph(
            title, version, build_date, include_build_identity=include_build_identity
        ))

    files[document_name] = ET.tostring(document_root, encoding="utf-8", xml_declaration=True)
    files[footer_part] = ET.tostring(footer_root, encoding="utf-8", xml_declaration=True)

    fd, temporary_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with ZipFile(temporary, "w", ZIP_DEFLATED) as archive:
            written = set()
            for info in infos:
                archive.writestr(info, files[info.filename])
                written.add(info.filename)
            for name, payload in files.items():
                if name not in written:
                    archive.writestr(name, payload)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def stamp_html(path: Path, *, title: str, version: str, build_date: str) -> None:
    text = path.read_text(encoding="utf-8")
    style_id = "bookworks-publication-identity-style"
    if f'id="{style_id}"' not in text:
        styles = (
            f'<style id="{style_id}">\n'
            '.bookworks-version { margin-top: -0.35rem; font-size: 0.9em; color: #666; }\n'
            '.bookworks-publication-identity { margin-top: 3rem; padding-top: 0.5rem; '
            'border-top: 1px solid #ddd; font-size: 0.75em; color: #666; text-align: right; }\n'
            '</style>'
        )
        text = text.replace("</head>", styles + "\n</head>")
    version_html = f'<p class="bookworks-version">Version {html.escape(version)}</p>'
    if 'class="bookworks-version"' not in text:
        date_match = re.search(r'(<p class="date">.*?</p>)', text, flags=re.DOTALL)
        if date_match:
            text = text[:date_match.end()] + "\n" + version_html + text[date_match.end():]
        else:
            header_end = text.find("</header>")
            if header_end >= 0:
                text = text[:header_end] + version_html + "\n" + text[header_end:]

    footer_html = (
        '<footer class="bookworks-publication-identity">'
        + html.escape(identity_text(title, version, build_date))
        + "</footer>"
    )
    text = re.sub(
        r'\n?<footer class="bookworks-publication-identity">.*?</footer>',
        "",
        text,
        flags=re.DOTALL,
    )
    text = text.replace("</body>", footer_html + "\n</body>")
    path.write_text(text, encoding="utf-8")


def _latex_escape(value: str) -> str:
    replacements = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
    }
    return "".join(replacements.get(char, char) for char in value)


def latex_title_date(build_date: str, version: str) -> str:
    return f"{_latex_escape(build_date)}\\\\{{\\small Version {_latex_escape(version)}}}"


def write_latex_identity(path: Path, *, title: str, version: str, build_date: str) -> None:
    left = _latex_escape(title)
    right = _latex_escape(f"Built {build_date} | v{version}")
    content = rf"""% Generated by BookWorks: reader-facing publication identity.
\makeatletter
\def\ps@bookworks{{%
  \def\@oddhead{{}}\def\@evenhead{{}}%
  \def\@oddfoot{{%
    \makebox[0.43\textwidth][l]{{\fontsize{{5.5}}{{6.5}}\selectfont {left}}}%
    \makebox[0.14\textwidth][c]{{\scriptsize\thepage}}%
    \makebox[0.43\textwidth][r]{{\fontsize{{5.5}}{{6.5}}\selectfont {right}}}%
  }}%
  \let\@evenfoot\@oddfoot
}}
\let\ps@plain\ps@bookworks
\let\ps@empty\ps@bookworks
\pagestyle{{bookworks}}
\makeatother
"""
    path.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--title", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--build-date", required=True)
    arguments = parser.parse_args()
    suffix = arguments.artifact.suffix.lower()
    kwargs = dict(title=arguments.title, version=arguments.version, build_date=arguments.build_date)
    if suffix == ".docx":
        stamp_docx(arguments.artifact, **kwargs)
    elif suffix == ".html":
        stamp_html(arguments.artifact, **kwargs)
    elif suffix == ".tex":
        write_latex_identity(arguments.artifact, **kwargs)
    else:
        raise SystemExit(f"unsupported artifact type: {suffix}")
