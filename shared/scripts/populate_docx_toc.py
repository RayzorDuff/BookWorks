"""Populate a labeled, separate-page and clickable DOCX table of contents.

Pandoc writes an empty TOC SDT. This inserts stable cached entries and links
to the document's existing bookmark anchors before DOCX-to-PDF conversion.
"""
from __future__ import annotations
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
ET.register_namespace("w", W)
def w(k): return "{"+W+"}"+k

def populate_toc(path: Path) -> int:
    with zipfile.ZipFile(path) as archive:
        parts = {entry.filename: archive.read(entry.filename) for entry in archive.infolist()}
    root = ET.fromstring(parts["word/document.xml"])
    body = root.find(w("body"))
    entries = []
    pending_anchor = None
    existing_names = {n.get(w("name")) for n in root.iter(w("bookmarkStart"))}
    used_ids = {int(n.get(w("id"))) for n in root.iter(w("bookmarkStart")) if (n.get(w("id")) or "").isdigit()}
    next_id = max(used_ids, default=0) + 1
    # Pandoc places bookmarkStart as a sibling immediately BEFORE each heading.
    for el in body:
        if el.tag == w("bookmarkStart"):
            candidate = el.get(w("name"))
            if candidate and not candidate.startswith("_"):
                pending_anchor = candidate
            continue
        if el.tag != w("p"):
            continue
        ppr = el.find(w("pPr"))
        style = ppr.find(w("pStyle")) if ppr is not None else None
        match = re.fullmatch(r"Heading([1-3])", style.get(w("val"), "")) if style is not None else None
        if match:
            label = "".join(" " if t.tag == w("tab") else t.text or ""
                            for t in el.iter() if t.tag in (w("t"), w("tab"))).strip()
            if label:
                # Pandoc often emits section numbers as adjacent runs without
                # an intervening space; make TOC labels readable.
                label = re.sub(r"^(\d+(?:\.\d+)*)\s*(?=[A-Za-z])", r"\1 ", label)
                # Some Pandoc headings have no bookmark, which breaks PAGEREF.
                # The cached TOC must not rely on Pandoc's bookmarks:
                # they can reference previous headings or disappear when
                # LibreOffice imports the DOCX. Use a unique bookmark placed
                # directly inside every actual heading.
                anchor = f"bw_toc_{len(entries)+1:04d}"
                while anchor in existing_names:
                    anchor += "_x"
                existing_names.add(anchor)
                bookmark_id = str(next_id)
                next_id += 1
                start = ET.Element(w("bookmarkStart"), {w("id"): bookmark_id, w("name"): anchor})
                end = ET.Element(w("bookmarkEnd"), {w("id"): bookmark_id})
                el.insert(1 if ppr is not None else 0, start)
                el.append(end)
                entries.append((int(match.group(1)), label, anchor))
            pending_anchor = None
        elif "".join(t.text or "" for t in el.iter(w("t"))).strip():
            pending_anchor = None
    if not entries:
        return 0
    updated = 0
    for sdt in root.iter(w("sdt")):
        props = sdt.find(w("sdtPr"))
        is_toc = any("TOC " in (n.text or "") for n in sdt.iter(w("instrText")))
        is_toc = is_toc or (props is not None and any(n.get(w("val")) == "bookworks-toc-cache" for n in props.findall(w("tag"))))
        if not is_toc:
            continue
        content = sdt.find(w("sdtContent"))
        if content is None:
            continue
        if props is None:
            props = ET.Element(w("sdtPr"))
            sdt.insert(0, props)
        if not any(n.get(w("val")) == "bookworks-toc-cache" for n in props.findall(w("tag"))):
            ET.SubElement(props, w("tag"), {w("val"): "bookworks-toc-cache"})
        for old in list(content):
            content.remove(old)
        # A new page and visible heading are publication structure, not a Canva theme.
        heading = ET.SubElement(content, w("p"))
        heading_props = ET.SubElement(heading, w("pPr"))
        ET.SubElement(heading_props, w("pStyle"), {w("val"): "TOCHeading"})
        ET.SubElement(heading_props, w("pageBreakBefore"))
        ET.SubElement(ET.SubElement(heading, w("r")), w("t")).text = "Table of Contents"
        for level, label, anchor in entries:
            p = ET.SubElement(content, w("p"))
            ppr = ET.SubElement(p, w("pPr"))
            ET.SubElement(ppr, w("pStyle"), {w("val"): f"TOC{level}"})
            holder = ET.SubElement(p, w("hyperlink"), {w("anchor"): anchor, w("history"): "1"}) if anchor else p
            run = ET.SubElement(holder, w("r"))
            ET.SubElement(run, w("t")).text = label
            if anchor:
                # Right-aligned page-reference tab stop after the linked heading.
                tabs = ppr.find(w("tabs"))
                if tabs is None:
                    tabs = ET.SubElement(ppr, w("tabs"))
                ET.SubElement(tabs, w("tab"), {w("val"): "right", w("leader"): "dot", w("pos"): "9360"})
                ET.SubElement(ET.SubElement(p, w("r")), w("tab"))
                # PAGEREF is dynamic: Word and LibreOffice can refresh it
                # when headings move, and DOCX retains an editable field.
                field = ET.SubElement(p, w("r"))
                ET.SubElement(field, w("fldChar"), {w("fldCharType"): "begin"})
                field = ET.SubElement(p, w("r"))
                ET.SubElement(field, w("instrText"), {"{http://www.w3.org/XML/1998/namespace}space": "preserve"}).text = " PAGEREF " + anchor + " \\h "
                field = ET.SubElement(p, w("r"))
                ET.SubElement(field, w("fldChar"), {w("fldCharType"): "separate"})
                field = ET.SubElement(p, w("r"))
                ET.SubElement(field, w("t")).text = "?"
                field = ET.SubElement(p, w("r"))
                ET.SubElement(field, w("fldChar"), {w("fldCharType"): "end"})
        updated += 1
    if updated:
        parts["word/document.xml"] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        temp = path.with_suffix(".toc.tmp")
        with zipfile.ZipFile(temp, "w") as dest:
            for name, data in parts.items():
                dest.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
        temp.replace(path)
    return len(entries) if updated else 0
