"""Inventory exact Canva-derived inputs used by one offline publication build."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path

def sha256(path:Path)->str:
    return hashlib.sha256(path.read_bytes()).hexdigest()

def canva_inputs(*,style_spec:Path|None, chapter_images:dict[str,Path],
                 cover:Path|None, source_root:Path|None)->list[dict]:
    output=[]
    def add(role:str,source:Path,chapter:str|None=None):
        if not source.is_file():
            return
        item={"role":role,"sha256":sha256(source),"size_bytes":source.stat().st_size,
              "filename":source.name}
        if chapter:item["chapter"]=chapter
        if source_root is not None:
            try:item["source_path"]=str(source.resolve().relative_to(source_root.resolve()))
            except ValueError:item["source_path"]="publication-local/"+source.name
        if role=="chapter_art":
            meta=source.with_suffix(".json")
            if meta.exists():
                try:
                    data=json.loads(meta.read_text(encoding="utf-8"))
                    for field in ("asset_id","updated_at","quality","rendition_design_id"):
                        if data.get(field) is not None:item[field]=data[field]
                except (OSError,ValueError,TypeError):
                    item["metadata_warning"]="unreadable"
        output.append(item)
    if style_spec:add("canva_style_spec",style_spec)
    if cover:add("publication_cover",cover)
    for chapter,source in sorted(chapter_images.items()):
        add("chapter_art",source,chapter)
    return output
