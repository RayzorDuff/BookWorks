"""Extract reusable artwork automatically from an existing Canva style guide PDF.

The first page is the default cover artwork source. We deliberately extract
embedded image layers (rather than rendering guide text onto a book cover).
Additional image layers are inventoried for decorative use. No new Canva pages
or YAML asset entries are required.
"""
from __future__ import annotations
from pathlib import Path
import hashlib
import yaml
from pypdf import PdfReader, PdfWriter
from PIL import Image
from pdf_backend import (as_bytes, has_vector_art, page_texts, placements, remove_all_text,
                         render)

def _images(page, *, min_px=220, min_area_ratio=.018):
    results={}
    area=float(page.cropbox.width)*float(page.cropbox.height)
    for xobject,box,_ in placements(page):
        key=xobject.indirect_reference.idnum
        region=(box[2]-box[0])*(box[3]-box[1])
        try:
            if min(xobject["/Width"],xobject["/Height"])<min_px: continue
            proportion=region/area
            if proportion<min_area_ratio: continue
            if key in results and results[key][0]>=proportion: continue
            img=xobject.decode_as_image().convert("RGB")
            results[key]=(proportion,img.width*img.height,key,img)
        except (ValueError,RuntimeError,OSError,NotImplementedError):
            continue
    return sorted(results.values(),reverse=True,key=lambda item:(item[0],item[1]))

def materialize_theme_art(spec_path: Path, *, destination: Path | None = None) -> dict[str,Path]:
    spec=yaml.safe_load(spec_path.read_text(encoding="utf-8")) if spec_path.is_file() else {"id":spec_path.parent.name}
    name=spec["id"]
    source=spec_path.parent / (name+".pdf")
    if not source.is_file():
        raise FileNotFoundError("Canva theme PDF missing: "+str(source))
    out={}
    folder=destination or spec_path.parent/"rendered-art"
    pages=PdfReader(source).pages
    if not len(pages):
        return out
    # Rasterizing only embedded images misses Canva's vector topography.
    # Render page 1 while removing live example typography. Preserve
    # all graphics and raster layers; do not copy sample title text.
    # Modify a working copy only; the Canva source PDF stays untouched.
    copy=PdfWriter()
    copy.add_page(pages[0])
    remove_all_text(copy,copy.pages[0])
    cover=as_bytes(copy)
    if has_vector_art(cover) or placements(copy.pages[0]):
        folder.mkdir(parents=True,exist_ok=True)
        target=folder/"cover_background.png"
        render(cover,0,2.5).save(target,format="PNG")
        out["cover_background"]=target
    first=_images(pages[0],min_area_ratio=.09)
    decorative=[]
    seen=set()
    texts=page_texts(source)
    for idx,page in enumerate(pages):
        if idx==len(pages)-1 and "BOOKWORKS_STYLE_SPEC_BEGIN" in texts[idx]:
            continue
        for coverage,pixels,key,img in _images(page,min_px=150,min_area_ratio=.008):
            digest=hashlib.sha256(img.tobytes()).hexdigest()
            if digest in seen:continue
            seen.add(digest)
            if idx==0 and first and key==first[0][2]:continue
            decorative.append((idx+1,coverage,pixels,img,digest))
    if decorative:
        folder.mkdir(parents=True,exist_ok=True)
        inventory=[]
        for page_number,coverage,pixels,img,digest in decorative:
            filename="page-%02d-%s.png"%(page_number,digest[:10])
            img.save(folder/filename,format="PNG")
            inventory.append({"page":page_number,"file":filename,"coverage":round(coverage,4),"sha256":digest})
        (folder/"inventory.yml").write_text(yaml.safe_dump({"images":inventory},sort_keys=False),encoding="utf-8")
        out["inventory"]=folder/"inventory.yml"
    return out
