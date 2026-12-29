"""Place an externally materialized cover before front matter in all outputs.

The manuscript remains generated without a cover; the cover is applied only after
Pandoc has completed layout, preserving table of contents ordering. No Canva API
calls are made during builds. The PDF front page contains no BookWorks footer.
"""
from __future__ import annotations

import base64
from html import escape
from io import BytesIO
from pathlib import Path
import re

from docx import Document
from docx.enum.text import WD_BREAK, WD_ALIGN_PARAGRAPH
from docx.shared import Inches
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from PIL import Image
from pypdf import PdfReader, PdfWriter


def prepend_docx_cover(docx_path: Path, image_path: Path, *, full_bleed: bool = False) -> None:
    document = Document(docx_path)
    section = document.sections[0]
    section.different_first_page_header_footer = True
    # Clear only first-page header/footer; existing default footer survives.
    for story in (section.first_page_header, section.first_page_footer):
        for paragraph in story.paragraphs:
            paragraph.text = ""
    body = document._body._body
    paragraph = document.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    # Pandoc can omit w:pgSz and w:pgMar; python-docx represents those as None.
    # Use US Letter / one-inch margins for cover sizing without altering the
    # manuscript's existing section properties or its pagination rules.
    page_width = section.page_width if section.page_width is not None else Inches(8.5)
    page_height = section.page_height if section.page_height is not None else Inches(11)
    left = section.left_margin if section.left_margin is not None else Inches(1)
    right = section.right_margin if section.right_margin is not None else Inches(1)
    top = section.top_margin if section.top_margin is not None else Inches(1)
    bottom = section.bottom_margin if section.bottom_margin is not None else Inches(1)
    usable_width = page_width - left - right
    usable_height = page_height - top - bottom
    if usable_width <= 0 or usable_height <= 0:
        raise ValueError('Invalid DOCX page geometry for publication cover')
    with Image.open(image_path) as img:
        ratio = img.height / img.width
    width = min(usable_width / 914400, usable_height / 914400 / ratio)
    if full_bleed:
        run = paragraph.add_run()
        shape = run.add_picture(str(image_path), width=page_width, height=page_height)
        inline = shape._inline
        anchor = OxmlElement("wp:anchor")
        for key, value in {"distT":"0", "distB":"0", "distL":"0",
                           "distR":"0", "simplePos":"0", "relativeHeight":"0",
                           "behindDoc":"1", "locked":"1",
                           "layoutInCell":"1", "allowOverlap":"1"}.items():
            anchor.set(key, value)
        simple = OxmlElement("wp:simplePos")
        simple.set("x","0")
        simple.set("y","0")
        anchor.append(simple)
        for axis in ("H","V"):
            pos = OxmlElement("wp:position"+axis)
            pos.set("relativeFrom","page")
            offset = OxmlElement("wp:posOffset")
            offset.text = "0"
            pos.append(offset)
            anchor.append(pos)
        extent = OxmlElement("wp:extent")
        extent.set("cx",str(page_width))
        extent.set("cy",str(page_height))
        anchor.append(extent)
        anchor.append(OxmlElement("wp:wrapNone"))
        for child in list(inline):
            if child.tag != qn("wp:extent"):
                anchor.append(child)
        inline.getparent().replace(inline,anchor)
    else:
        paragraph.add_run().add_picture(str(image_path), width=Inches(width))
    # Use a page break on the cover paragraph itself. A separate break run
    # can produce an orphaned page when the following TOC has pageBreakBefore.
    if not full_bleed:
        paragraph.add_run().add_break(WD_BREAK.PAGE)
    if full_bleed:
        # Remove Pandoc's orphaned visible front matter before the generated
        # contents control. The Canva cover already carries those metadata.
        toc_control = None
        for child in body:
            if child.tag == qn("w:sdt") and (
                any("TOC " in (node.text or "") for node in child.iter(qn("w:instrText")))
                or any(node.get(qn("w:val")) == "bookworks-toc-cache" for node in child.iter(qn("w:tag")))
            ):
                toc_control = child
                break
        if toc_control is not None:
            for child in list(body):
                if child is toc_control:
                    break
                if child.tag == qn("w:p"):
                    body.remove(child)
            # The cover itself ends with a page break; TOCHeading must not
            # insert another blank page after it.
            for paragraph_element in toc_control.iter(qn("w:p")):
                style = paragraph_element.find(qn("w:pPr"))
                if style is None:
                    continue
                marker = style.find(qn("w:pStyle"))
                if marker is None or marker.get(qn("w:val")) != "TOCHeading":
                    continue
                break_before = style.find(qn("w:pageBreakBefore"))
                if break_before is not None:
                    style.remove(break_before)
                break
    if full_bleed:
        # Pandoc may place pageBreakBefore on the paragraph immediately
        # following the cover (including inside an SDT). The cover already
        # ends with a page break, so remove this redundant break.
        first_content = next((node for node in body if node.tag != qn("w:sectPr")), None)
        if first_content is not None:
            for node in first_content.iter(qn("w:p")):
                ppr = node.find(qn("w:pPr"))
                if ppr is not None:
                    marker = ppr.find(qn("w:pageBreakBefore"))
                    if marker is not None:
                        ppr.remove(marker)
                break
    if full_bleed:
        # A single page transition belongs to the TOC, not to both
        # the cover paragraph and the TOC heading.
        for child in body:
            if child.tag != qn("w:sdt"):
                continue
            for item in child.iter(qn("w:p")):
                ppr = item.find(qn("w:pPr"))
                if ppr is None:
                    ppr = OxmlElement("w:pPr")
                    item.insert(0, ppr)
                marker = ppr.find(qn("w:pageBreakBefore"))
                if marker is None:
                    marker = OxmlElement("w:pageBreakBefore")
                    ppr.append(marker)
                marker.set(qn("w:val"), "1")
                break
            break
    # insert before existing content, preserving DOCX TOC and other elements.
    body.remove(paragraph._p)
    body.insert(0, paragraph._p)
    document.save(docx_path)


def prepend_pdf_cover(pdf_path: Path, image_path: Path) -> None:
    with Image.open(image_path) as source:
        cover = source.convert("RGB")
        encoded = BytesIO()
        cover.save(encoded, format="PDF", resolution=300)
        encoded.seek(0)
        cover_pdf = PdfReader(encoded)
        original = PdfReader(str(pdf_path))
        writer = PdfWriter()
        writer.add_page(cover_pdf.pages[0])
        # Import named destinations, internal links and the outline with the pages.
        writer.append(original, import_outline=True)
        writer.write(str(pdf_path))


def prepend_html_cover(html_path: Path, image_path: Path, *, author: str = "", date: str = "") -> None:
    text = html_path.read_text(encoding="utf-8")
    blob = base64.b64encode(image_path.read_bytes()).decode("ascii")
    prefix = (
        '<style id="bookworks-cover-style">'
        '.bookworks-cover{display:flex;justify-content:center;align-items:center;'
        'break-after:page;page-break-after:always;margin:0 auto 2rem;width:100%;max-width:100%}'
        '.bookworks-cover img{display:block;width:100%;height:auto;max-width:100%;object-fit:contain}'
        '@media print{.bookworks-cover{height:100vh;margin:0;break-after:page}'
        '.bookworks-cover img{max-height:100%;max-width:100%;object-fit:contain}'
        'header#title-block-header{display:none}}'
        '</style>'
    )
    from html import escape
    footer = ' · '.join(escape(value) for value in (author, date) if value)
    markup = '<div class="bookworks-cover" aria-label="Publication cover"><img alt="Publication cover" src="data:image/png;base64,' + blob + '"></div>'
    if footer:
        markup += '<p class="bookworks-cover-meta" style="text-align:center;margin:-1rem auto 2rem;font-size:.9em">' + footer + '</p>'
    if "</head>" not in text or not re.search(r"<body(?:\s[^>]*)?>", text):
        raise ValueError("Unexpected Pandoc HTML document structure")
    text = text.replace("</head>", prefix + "</head>", 1)
    text = re.sub(r"(<body(?:\s[^>]*)?>)", lambda m: m.group(1) + "\n" + markup, text, count=1)
    html_path.write_text(text, encoding="utf-8")


def add_docx_toc_logo(docx_path: Path, logo_path: Path) -> None:
    """Insert a small brand mark above the first DOCX TOC, not on chapters."""
    document = Document(docx_path)
    body = document._body._body
    for child in body:
        if child.tag != qn("w:sdt"):
            continue
        if not any("TOC " in (node.text or "") for node in child.iter(qn("w:instrText"))) and not any(
            node.get(qn("w:val")) == "bookworks-toc-cache" for node in child.iter(qn("w:tag"))
        ):
            continue
        paragraph = document.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.add_run().add_picture(str(logo_path), width=Inches(0.85))
        body.remove(paragraph._p)
        body.insert(list(body).index(child), paragraph._p)
        document.save(docx_path)
        return
    raise ValueError("Cannot locate DOCX table of contents for logo insertion")


def add_html_toc_logo(html_path: Path, logo_path: Path, alt: str = 'Publication logo') -> None:
    """Brand Pandoc's HTML TOC with the same archived, verified logo."""
    text = html_path.read_text(encoding="utf-8")
    blob = base64.b64encode(logo_path.read_bytes()).decode("ascii")
    markup = ('<div class="bookworks-toc-logo" style="text-align:center;margin:1rem 0">'
              '<img alt="' + escape(alt, quote=True) + '" style="width:85px;height:auto" '
              'src="data:image/png;base64,' + blob + '"></div>')
    # Only add a logo to an actual TOC. Never fall back to the document
    # beginning: the cover image already contains the branded mark.
    patterns = (
        r'<(?:nav|div)\b[^>]*\bid=["\\\'](?:TOC|toc)["\\\'][^>]*>',
        r'<h[1-6]\b[^>]*>\s*(?:Table of Contents|Contents)\s*</h[1-6]>',
    )
    match = next((m for pattern in patterns
                  if (m := re.search(pattern, text, flags=re.IGNORECASE))), None)
    if match is None:
        print("HTML has no TOC; omitting optional TOC logo")
        return
    text = text[:match.start()] + markup + text[match.start():]
    html_path.write_text(text, encoding="utf-8")
