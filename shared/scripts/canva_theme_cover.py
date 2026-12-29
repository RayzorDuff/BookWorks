"""Composite live publication metadata onto validated Canva cover-background art."""
from __future__ import annotations
from pathlib import Path
import textwrap
from PIL import Image, ImageDraw, ImageFont, ImageOps

def _font(size:int):
    candidates=("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
                "/System/Library/Fonts/Supplemental/Georgia.ttf",
                "/Library/Fonts/Georgia.ttf")
    for font in candidates:
        if Path(font).is_file():
            return ImageFont.truetype(font,size)
    return ImageFont.load_default()

def compose_cover(background:Path, destination:Path, *, title:str, subtitle:str="",author:str="",date:str="", ink_color:str="#253C35", paper_color:str="#F6F4EC", logo:Path|None=None, mask_background_branding:bool=False, html_crop:bool=False) -> Path:
    with Image.open(background) as image:
        art=ImageOps.fit(image.convert("RGB"),(2550,3300),method=Image.Resampling.LANCZOS,centering=(.5,.5))
    w,h=art.size
    if mask_background_branding:
        # The archived theme background carries two baked-in marks in its upper
        # portion. Mask that branding without altering the archived original.
        ImageDraw.Draw(art).rectangle((0, 0, w, int(h*.40)), fill=paper_color)
    draw=ImageDraw.Draw(art)
    # A calm clear field for variable book metadata, avoiding visual competition.
    left=int(w*.10)
    right=int(w*.90)
    y=int(h*.38)
    bottom=int(h*.73)
    from PIL import ImageColor
    paper=ImageColor.getrgb(paper_color)
    ink=ImageColor.getrgb(ink_color)
    overlay=Image.new("RGBA",art.size,(0,0,0,0))
    panel=ImageDraw.Draw(overlay)
    panel.rounded_rectangle((left,int(h*.25),right,bottom),radius=int(w*.025),fill=(*paper,165))
    art=Image.alpha_composite(art.convert("RGBA"),overlay).convert("RGB")
    draw=ImageDraw.Draw(art)
    if logo is not None and Path(logo).is_file():
        with Image.open(logo) as emblem:
            emblem=emblem.convert("RGBA")
            emblem.thumbnail((int(w*.25),int(h*.14)),Image.Resampling.LANCZOS)
            art.paste(emblem,((w-emblem.width)//2,int(h*.27)),emblem)
        y=max(y,int(h*.43))
    display=_font(max(18,int(w*.041)))
    body=_font(max(14,int(w*.021)))
    for line in textwrap.wrap(title,width=31,break_long_words=False):
        draw.text((left+int(w*.05),y),line,fill=ink,font=display)
        y+=int(w*.057)
    if subtitle:
        y+=int(h*.025)
        for line in textwrap.wrap(subtitle,width=56,break_long_words=False):
            draw.text((left+int(w*.05),y),line,fill=ink,font=body)
            y+=int(w*.028)
    if author:
        draw.text((left+int(w*.05),bottom-int(h*.09)),author,fill=ink,font=body)
    if date:
        draw.text((left+int(w*.05),bottom-int(h*.05)),date,fill=ink,font=body)
    destination.parent.mkdir(parents=True,exist_ok=True)
    if html_crop:
        # Keep the original typography scale; discard print-page whitespace.
        art = art.crop((0, int(h*.31), w, int(h*.62)))
    art.save(destination,format="PNG")
    return destination
