"""Pin a validated Canva-derived style snapshot for reproducible offline CI builds."""
from __future__ import annotations
import sys
import argparse
from pathlib import Path
import yaml
from canva_style_spec import load_spec

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import canva_settings, collection_root  # noqa: E402

ROOT = collection_root()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--style",required=True)
    args=parser.parse_args()
    local=ROOT/".bookworks.local.yml"
    settings=yaml.safe_load(local.read_text(encoding="utf-8")) if local.is_file() else {}
    workspace=((settings or {}).get("asset_roots") or {}).get(canva_settings()["workspace"])
    if not workspace:
        raise SystemExit(f"Configure asset_roots.{canva_settings()['workspace']} before promotion")
    source=Path(workspace)/"canva"/"styles"/args.style/"style-spec.yml"
    config,css=load_spec(source)
    if config["id"]!=args.style:
        raise SystemExit("Canva style ID differs from requested style")
    target=ENGINE_ROOT / "shared"/"styles"/"canva-cache"/(args.style+".yml")
    target.parent.mkdir(parents=True,exist_ok=True)
    # Store validated Canva source values, not manually transcribed CSS/DOCX.
    data=yaml.safe_load(source.read_text(encoding="utf-8"))
    target.write_text(yaml.safe_dump(data,sort_keys=False),encoding="utf-8")
    print(f"Promoted Canva source specification into versioned offline fallback: {target}")
    print("Review the generated change and commit it; builds in GitHub Actions will use this when local Canva sources are unavailable.")

if __name__=="__main__":
    main()
