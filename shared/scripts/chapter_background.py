"""Chapter-page photographic backgrounds for public editions.

The image is anchored behind the chapter heading, while live text remains
editable and selectable. A light veil is baked into the presentation copy,
never into the archived source image.
"""
from __future__ import annotations
import base64
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from PIL import Image, ImageOps

from chapter_art import slugify

def _veil(source: Path, destination: Path, width=1400, height=470):
    with Image.open(source) as original:
        image=ImageOps.fit(original.convert("RGB"), (width,height), method=Image.Resampling.LANCZOS)
        # Legibility takes priority; retain the landscape as a visible backdrop.
        image=Image.blend(image,Image.new("RGB",image.size,"#f6f4ec"),0.30)
        image.save(destination,format="JPEG",quality=88)

def decorate_docx_backgrounds(path:Path, images:dict[str,Path])->int:
    if not images:return 0
    doc=Document(path)
    count=0
    with TemporaryDirectory(prefix="bookworks-background-") as temp:
        for heading in doc.paragraphs:
            if heading.style.name not in ("Heading 1","Heading1"):continue
            source=images.get(slugify(heading.text))
            if not source:continue
            # Pandoc commonly puts the ordinal in a separate run; remove it
            # across runs without changing the chapter identity used by the TOC.
            for run in heading.runs:
                if not run.text.strip():
                    continue
                if re.fullmatch(r'\s*\d+\s*', run.text):
                    run.text = ''
                    continue
                run.text = re.sub(r'^\s*\d+\s+', '', run.text, count=1)
                break
            heading.alignment=WD_ALIGN_PARAGRAPH.CENTER
            backdrop=Path(temp)/f"chapter-{count}.jpg"
            _veil(source,backdrop)
            # Place an anchored drawing behind document text at the start
            # of the chapter. It follows the heading if pagination changes.
            shape=heading.add_run().add_picture(str(backdrop),width=Inches(6.5),height=Inches(2.2))
            inline=shape._inline
            anchor=OxmlElement("wp:anchor")
            for key,value in {"distT":"0","distB":"0","distL":"0","distR":"0",
                              "simplePos":"0","relativeHeight":"0","behindDoc":"1",
                              "locked":"1","layoutInCell":"0","allowOverlap":"1"}.items():
                anchor.set(key,value)
            xy=OxmlElement("wp:simplePos");xy.set("x","0");xy.set("y","0");anchor.append(xy)
            horizontal=OxmlElement("wp:positionH");horizontal.set("relativeFrom","margin")
            offset=OxmlElement("wp:posOffset");offset.text="0";horizontal.append(offset);anchor.append(horizontal)
            vertical=OxmlElement("wp:positionV");vertical.set("relativeFrom","paragraph")
            offset=OxmlElement("wp:posOffset");offset.text="0";vertical.append(offset);anchor.append(vertical)
            for child in list(inline):
                if child.tag in (qn("wp:extent"),qn("wp:effectExtent")):anchor.append(child)
            anchor.append(OxmlElement("wp:wrapNone"))
            for child in list(inline):
                if child.tag not in (qn("wp:extent"),qn("wp:effectExtent")):anchor.append(child)
            inline.getparent().replace(inline,anchor)
            # Suppress the Canva heading rule only on this photographic heading.
            # Leave the shared Heading 1 style and all other books unchanged.
            ppr = heading._p.get_or_add_pPr()
            borders = ppr.find(qn("w:pBdr"))
            if borders is None:
                borders = OxmlElement("w:pBdr")
                ppr.append(borders)
            for edge in ("bottom", "top", "between"):
                element = borders.find(qn(f"w:{edge}"))
                if element is None:
                    element = OxmlElement(f"w:{edge}")
                    borders.append(element)
                element.set(qn("w:val"), "nil")
            # Reserve the entire banner height in document flow. Anchored
            # images do not otherwise displace the following body paragraph.
            heading.paragraph_format.space_after=Inches(2.05)
            count+=1
        if count:doc.save(path)
    return count

def decorate_html_backgrounds(path:Path, images:dict[str,Path])->int:
    if not images:return 0
    content=path.read_text(encoding="utf-8")
    # Pandoc emits chapter headings as h1, often with an anchor inside.
    pattern=re.compile(r"(<h1\b[^>]*>.*?</h1>)", re.I|re.S)
    count=0
    def replace(match):
        nonlocal count
        title=unescape(re.sub(r"<[^>]+>","",match.group(1)))
        source=images.get(slugify(title))
        if not source:return match.group(0)
        with TemporaryDirectory(prefix="bookworks-html-bg-") as temp:
            rendered=Path(temp)/"background.jpg"
            _veil(source,rendered)
            encoded=base64.b64encode(rendered.read_bytes()).decode("ascii")
        count+=1
        clean_heading=re.sub(r'(<h1\b[^>]*>\s*(?:<[^>]+>\s*)*)\d+\s+', r'\1', match.group(1), count=1, flags=re.I)
        return (f'<div class="bw-chapter-banner" style="background-image:url(data:image/jpeg;base64,{encoded})">'
                +clean_heading+"</div>")
    content=pattern.sub(replace,content)
    if count:
        css="""<style>
.bw-chapter-banner{background-size:cover;background-position:center;
 background-repeat:no-repeat;min-height:2.2in;padding:0.4in;
 display:flex;align-items:center;box-sizing:border-box;
 break-before:page;page-break-before:always}
.bw-chapter-banner h1{border:0!important;border-bottom:0!important;
 box-shadow:none!important;text-decoration:none!important;color:#253c35;text-shadow:0 1px 3px #f6f4ec;
 margin:0;font-size:2rem;text-align:center;width:100%}
@media(max-width:700px){.bw-chapter-banner{min-height:12rem;padding:1rem}}
@media print{.bw-chapter-banner{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
</style>"""
        content=content.replace("</head>",css+"</head>",1)
        path.write_text(content,encoding="utf-8")
    return count
