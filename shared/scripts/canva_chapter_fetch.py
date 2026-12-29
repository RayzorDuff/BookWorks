"""Archive high-quality Canva image-asset renderings in BookWorksSources.

Canva does not publish an original-file download endpoint for user assets.
Create a stable design from each asset, export it as PNG, and cache it.
The rendition design is recreated only when the source image changes.
"""
from __future__ import annotations
import json
import shutil
import time
import sys
from pathlib import Path
from urllib.parse import quote,urlparse
sys.path.append(str(Path(__file__).resolve().parent))
from engine_context import canva_settings  # noqa: E402
from urllib.error import HTTPError
import yaml
from canva_source_fetch import api,access_token,config_root,read_yaml,request,digest

def _export_png(token,design_id):
    job=api("/exports",token,{"design_id":design_id,"format":{"type":"png","width":1800,"lossless":True}})["job"]
    for _ in range(45):
        if job.get("status")!="in_progress":break
        time.sleep(2)
        job=api("/exports/"+quote(job["id"],safe=""),token)["job"]
    if job.get("status")!="success":
        raise RuntimeError("Canva PNG export failed: "+str(job.get("error") or job.get("status")))
    urls=job.get("urls") or []
    if len(urls)!=1:raise ValueError("Expected one PNG page from Canva rendition design")
    parsed=urlparse(urls[0])
    if parsed.scheme!="https" or not (parsed.hostname or "").endswith(".canva.com"):
        raise ValueError("Unexpected Canva export URL host")
    data=request(urls[0])
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Canva export returned something other than PNG")
    return data

def _create_rendition(token,asset_id,chapter):
    # Canvas dimensions are high enough for a 5.5-inch wide chapter image
    # at approximately 300 dpi. This is a rendition, not original file bytes.
    design=api("/designs",token,{
        "type":"type_and_asset",
        "design_type":{"type":"custom","width":1200 if chapter=="cover" else 1800,"height":1800 if chapter=="cover" else 1200},
        "asset_id":asset_id,
        "title":"BookWorks Chapter Artwork - "+chapter,
    })["design"]
    return design["id"]

def fetch_chapter_assets(config_path:Path,manifest:Path)->tuple[int,int]:
    manifest_data=yaml.safe_load(manifest.read_text(encoding="utf-8"))
    root=config_root(read_yaml(config_path))
    archive=root/"canva"/"chapter-art"/manifest_data["publication"]
    archive.mkdir(parents=True,exist_ok=True)
    refreshed=retained=0
    token=access_token()
    for item in manifest_data["artwork"]:
        chapter,asset_id=item["chapter"],item["asset_id"]
        if not chapter or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in chapter):
            raise ValueError("Unsafe chapter art filename")
        dest=archive/(chapter+".png")
        meta_path=archive/(chapter+".json")
        previous=json.loads(meta_path.read_text()) if meta_path.is_file() else {}
        try:
            asset=api("/assets/"+quote(asset_id,safe=""),token)["asset"]
            changed=asset.get("updated_at")!=previous.get("updated_at") or asset_id!=previous.get("asset_id")
            intact=dest.is_file() and previous.get("sha256")==digest(dest.read_bytes())
            if not changed and intact and previous.get("quality")=="design-export-1800px":
                retained+=1;continue
            rendition=previous.get("rendition_design_id") if not changed else None
            if not rendition:
                rendition=_create_rendition(token,asset_id,chapter)
            image=_export_png(token,rendition)
            from PIL import Image
            from io import BytesIO
            with Image.open(BytesIO(image)) as im:
                if im.width<1200:raise ValueError("Canva output resolution below 1200 pixels")
            temp=archive/(chapter+".png.tmp")
            temp.write_bytes(image)
            if dest.exists():
                rev=archive/"revisions"/chapter
                rev.mkdir(parents=True,exist_ok=True)
                label=str(previous.get("updated_at") or "old")+"-"+str(previous.get("sha256") or "")[:12]
                shutil.copy2(dest,rev/(label+".png"))
            temp.replace(dest)
            meta_path.write_text(json.dumps({
                "asset_id":asset_id,"chapter":chapter,"updated_at":asset.get("updated_at"),
                "source_folder_id":item.get("folder_id",manifest_data["folder_id"]),
                "rendition_design_id":rendition,"quality":"design-export-1800px",
                "sha256":digest(image),
            },indent=2)+"\n",encoding="utf-8")
            refreshed+=1
        except (HTTPError,OSError,ValueError,RuntimeError,KeyError) as exc:
            if dest.is_file():
                print(f"WARNING: {chapter}: Canva export failed ({exc}); using archived image")
                retained+=1
            else:
                print(f"WARNING: {chapter}: Canva export unavailable ({exc}); omitting this chapter image")
    return refreshed,retained

if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--local",default=".bookworks.local.yml")
    parser.add_argument("--manifest",default=canva_settings()["chapter_art"])
    args=parser.parse_args()
    fetched,cached=fetch_chapter_assets(Path(args.local),Path(args.manifest))
    print(f"Chapter artwork: {fetched} exported, {cached} retained")
