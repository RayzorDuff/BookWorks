"""Apply reproducible decorative Canva motif at chapter headings.

Derives motif from the existing cover background's bottom cartographic region;
does not insert factual example maps or sample guide figures.
"""
from __future__ import annotations
import base64
from pathlib import Path
import re
from PIL import Image, ImageEnhance
from docx import Document
from docx.shared import Inches
from docx.enum.text import WD_BREAK

def make_chapter_motif(background: Path, destination: Path) -> Path:
    with Image.open(background) as source:
        image=source.convert("RGB")
    w,h=image.size
    # Landscape strip from lower cover where contour drawings live.
    crop=image.crop((int(w*.06),int(h*.75),int(w*.94),int(h*.91)))
    crop=ImageEnhance.Contrast(crop).enhance(.85)
    destination.parent.mkdir(parents=True,exist_ok=True)
    crop.save(destination)
    return destination

def decorate_docx(path: Path, motif: Path) -> int:
    document=Document(path)
    count=0
    for p in document.paragraphs:
        if p.style.name not in ("Heading 1","Heading1"):
            continue
        original=p.text
        if not original.strip(): continue
        # Add motif after the heading, leaving bookmark anchors and heading
        # content untouched; keep width inside manuscript body margins.
        added=document.add_paragraph(style="Normal")
        added.add_run().add_picture(str(motif),width=Inches(5.5))
        p._p.addnext(added._p)
        count+=1
    if count: document.save(path)
    return count

def decorate_html(path: Path, motif: Path) -> int:
    html=path.read_text(encoding="utf-8")
    data=base64.b64encode(motif.read_bytes()).decode("ascii")
    markup='<div class="bookworks-chapter-motif" aria-hidden="true"><img alt="" src="data:image/png;base64,'+data+'"></div>'
    html,n=re.subn(r'(?=<h1(?:\\s|>))',lambda m: markup,html)
    if n:
        html=html.replace("</head>",'<style>.bookworks-chapter-motif{margin:1rem 0 .3rem}.bookworks-chapter-motif img{width:100%;height:0.58in;object-fit:cover;opacity:.8}</style></head>',1)
        path.write_text(html,encoding="utf-8")
    return n
