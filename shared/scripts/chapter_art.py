"""Deterministic editorial placement for chapter-named Canva artwork.

Automatic selection uses chapter prose length and stable chapter identity.
Wrapped shapes use Word's floating drawing anchor, not an inline block.
"""
from __future__ import annotations
import base64
from html import unescape
from pathlib import Path
import re
import unicodedata
import zlib
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches

SUFFIXES=(".png",".jpg",".jpeg",".webp")
def slugify(text: str) -> str:
    plain=unicodedata.normalize("NFKD",text).encode("ascii","ignore").decode("ascii").lower()
    plain=re.sub(r"^\s*\d+(?:\.\d+)*\s+","",plain)
    return re.sub(r"-+","-",re.sub(r"[^a-z0-9]+","-",plain)).strip("-")

def chapter_images(book_dir: Path) -> dict[str,Path]:
    folder=book_dir/"assets"/"images"/"chapter-art"
    if not folder.is_dir():
        return {}
    images={}
    for image in sorted(folder.iterdir()):
        if image.is_file() and image.suffix.lower() in SUFFIXES:
            key=slugify(image.stem)
            if key in images: raise ValueError(f"Duplicate chapter artwork slug {key}: {image}")
            images[key]=image
    return images

def chapter_layout(title: str, opening_words: int) -> tuple[str,float]:
    """Stable variety; short openings get wider figures, longer text wraps."""
    seed=zlib.crc32(slugify(title).encode("utf-8"))
    # Alternate sides with stable per-chapter identity, not build-time randomness.
    side="left" if seed%2==0 else "right"
    if opening_words<70:
        return ("center",4.5 if seed%3 else 4.9)
    if opening_words<145:
        return (side,2.65 if seed%3 else 2.95)
    return (side,2.25 if seed%3 else 2.6)

def _floating_image(paragraph, picture:Path, width:float, side:str):
    shape=paragraph.add_run().add_picture(str(picture),width=Inches(width))
    inline=shape._inline
    anchor=OxmlElement("wp:anchor")
    for key,value in {"distT":"0","distB":"63500","distL":"114300",
                      "distR":"114300","simplePos":"0","relativeHeight":"0",
                      "behindDoc":"0","locked":"0","layoutInCell":"1",
                      "allowOverlap":"0"}.items(): anchor.set(key,value)
    xy=OxmlElement("wp:simplePos");xy.set("x","0");xy.set("y","0");anchor.append(xy)
    h=OxmlElement("wp:positionH");h.set("relativeFrom","column")
    alignment=OxmlElement("wp:align");alignment.text=side
    h.append(alignment);anchor.append(h)
    v=OxmlElement("wp:positionV");v.set("relativeFrom","paragraph")
    offset=OxmlElement("wp:posOffset");offset.text="0";v.append(offset);anchor.append(v)
    # WordprocessingDrawing anchor child order matters: extent, optional
    # effectExtent, wrap, docPr, cNvGraphicFramePr, graphic.
    children=list(inline)
    for child in children:
        if child.tag in (qn("wp:extent"),qn("wp:effectExtent")):
            anchor.append(child)
    if side=="center":
        anchor.append(OxmlElement("wp:wrapTopAndBottom"))
    else:
        wrap=OxmlElement("wp:wrapSquare")
        wrap.set("wrapText","largest")
        anchor.append(wrap)
    for child in children:
        if child.tag not in (qn("wp:extent"),qn("wp:effectExtent")):
            anchor.append(child)
    inline.getparent().replace(inline,anchor)

def decorate_docx_chapters(path:Path,images:dict[str,Path])->int:
    if not images:return 0
    document=Document(path)
    paragraphs=list(document.paragraphs)
    changed=0
    for index,heading in enumerate(paragraphs):
        if heading.style.name not in ("Heading 1","Heading1"):continue
        picture=images.get(slugify(heading.text))
        if picture is None:continue
        next_section=[]
        for paragraph in paragraphs[index+1:]:
            if paragraph.style.name in ("Heading 1","Heading1"):break
            if paragraph.style.name.startswith("Heading"):break
            if paragraph.text.strip():next_section.append(paragraph.text)
            if len(" ".join(next_section).split())>=180:break
        words=len(" ".join(next_section).split())
        side,width=chapter_layout(heading.text,words)
        if side=="center":
            # A centered image remains an intentional separate illustration block.
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            art=document.add_paragraph(style="Normal")
            art.paragraph_format.space_after=Inches(0)
            art.paragraph_format.space_before=Inches(0)
            art.alignment=WD_ALIGN_PARAGRAPH.CENTER
            art.add_run().add_picture(str(picture),width=Inches(width))
            heading._p.addnext(art._p)
        else:
            # Anchor the floating art to the first real body paragraph, not
            # an inserted empty paragraph. Otherwise Word/LibreOffice reserves
            # a blank line before the text that wraps alongside the image.
            first_body=next((
                paragraph for paragraph in paragraphs[index+1:]
                if paragraph.style.name not in ("Heading 1","Heading1")
                and not paragraph.style.name.startswith("Heading")
                and paragraph.text.strip()
            ),None)
            if first_body is None:
                continue
            _floating_image(first_body,picture,width,side)
        changed+=1
    if changed:document.save(path)
    return changed

def decorate_html_chapters(path:Path,images:dict[str,Path])->int:
    if not images:return 0
    content=path.read_text(encoding="utf-8")
    pattern=re.compile(r"(<h1\b[^>]*>.*?</h1>)(.*?)(?=<h1\b|</body>|\Z)",re.I|re.S)
    count=0
    def change(match):
        nonlocal count
        heading=unescape(re.sub(r"<[^>]+>","",match.group(1)))
        picture=images.get(slugify(heading))
        if picture is None:return match.group(0)
        prose=unescape(re.sub(r"<[^>]+>"," ",match.group(2)))
        words=len(prose.split())
        side,width=chapter_layout(heading,min(words,180))
        encoded=base64.b64encode(picture.read_bytes()).decode("ascii")
        typ="image/png" if picture.suffix.lower()==".png" else "image/jpeg" if picture.suffix.lower() in (".jpg",".jpeg") else "image/webp"
        fig=(f'<figure class="bookworks-chapter-art bw-art-{side}" style="--bw-art-width:{width}in">'
             f'<img alt="" src="data:{typ};base64,{encoded}"></figure>')
        count+=1
        return match.group(1)+fig+match.group(2)
    content=pattern.sub(change,content)
    if count:
        css="""<style>
.bookworks-chapter-art{margin:.2rem 0 .8rem;max-width:100%;break-inside:avoid}
.bookworks-chapter-art img{display:block;width:100%;height:auto}
.bw-art-left{float:left;width:var(--bw-art-width);margin-right:1.1rem}
.bw-art-right{float:right;width:var(--bw-art-width);margin-left:1.1rem}
.bw-art-center{width:var(--bw-art-width);margin-left:auto;margin-right:auto;clear:both}
h1{clear:both}
@media(max-width:600px){.bw-art-left,.bw-art-right{float:none;margin:1rem auto;width:min(100%,var(--bw-art-width))}}
</style>"""
        content=content.replace("</head>",css+"</head>",1)
        path.write_text(content,encoding="utf-8")
    return count
