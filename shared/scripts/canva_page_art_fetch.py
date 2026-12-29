"""Render an existing multi-page Canva artwork design into archived book assets.

The source design is fetched separately by canva_source_fetch.py. All artwork
stays in BookWorksSources; local builds use archives and never call Canva.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import sys
from pathlib import Path
import shutil
import yaml
from pypdf import PdfReader
from canva_source_fetch import config_root,read_yaml

sys.path.append(str(Path(__file__).resolve().parent))
from engine_context import canva_settings  # noqa: E402
from pdf_backend import render  # noqa: E402


def digest(path:Path)->str:
    return hashlib.sha256(path.read_bytes()).hexdigest()

def materialize(config_path:Path,manifest_path:Path)->tuple[int,int]:
    conf=yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    root=config_root(read_yaml(config_path))
    source=root/"canva"/conf["design_slug"]/(conf["design_slug"]+".pdf")
    if not source.is_file():
        print("Canva artwork design PDF unavailable; keeping previous chapter archive")
        return 0,0
    dest=root/"canva"/"chapter-art"/conf["publication"]
    dest.mkdir(parents=True,exist_ok=True)
    meta_path=dest/"page-art-metadata.json"
    last=json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    source_hash=digest(source)
    mappings=[("cover",int(conf["cover_page"]))]+[(entry["chapter"],int(entry["page"])) for entry in conf["chapters"]]
    page_ids=[page for _,page in mappings]
    if len(set(page_ids))!=len(page_ids):
        raise ValueError("Duplicate Canva artwork page mapping")
    changed=skipped=0
    pages=PdfReader(source).pages
    if any(page<1 or page>len(pages) for page in page_ids):
        raise ValueError(f"Artwork manifest page exceeds {len(pages)}-page Canva design")
    for chapter,page in mappings:
        target=dest/("cover.png" if chapter=="cover" else chapter+".png")
        if last.get("source_sha256")==source_hash and last.get("pages",{}).get(chapter)==page and target.is_file() and last.get("images",{}).get(chapter)==digest(target):
            skipped+=1
            continue
        box=pages[page-1].cropbox
        if pages[page-1].rotation in (90,270):
            width,height=float(box.height),float(box.width)
        else:
            width,height=float(box.width),float(box.height)
        if chapter=="cover" and width >= height:
            raise ValueError("Configured cover page is not portrait")
        if chapter!="cover" and width <= height:
            raise ValueError(f"Chapter {chapter} page is not landscape")
        temp=dest/(target.name+".tmp")
        render(source,page-1,2.3).save(temp,format="PNG")
        if target.is_file() and digest(target)!=digest(temp):
            archive=dest/"revisions"/chapter
            archive.mkdir(parents=True,exist_ok=True)
            shutil.copy2(target,archive/(digest(target)[:16]+".png"))
        temp.replace(target)
        changed+=1
    previous=last.get("images",{})
    updated={chapter:digest(dest/("cover.png" if chapter=="cover" else chapter+".png")) for chapter,_ in mappings}
    meta_path.write_text(json.dumps({
        "design_id":conf["design_id"],"source_sha256":source_hash,
        "pages":dict(mappings),"images":updated,"quality":"canva-design-page-render",
    },indent=2)+"\n",encoding="utf-8")
    return changed,skipped

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--local",default=".bookworks.local.yml")
    parser.add_argument("--manifest",default=canva_settings()["page_art"])
    args=parser.parse_args()
    changed,cached=materialize(Path(args.local),Path(args.manifest))
    print(f"Canva page artwork: {changed} materialized, {cached} retained")
