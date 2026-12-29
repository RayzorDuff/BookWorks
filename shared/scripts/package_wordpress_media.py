#!/usr/bin/env python3
"""Package explicitly approved local images for deployment-host WordPress draft media sync.

No WordPress writes. The input plan must enumerate every approved asset and
its role. The output directory can be transferred independently of Git.
"""
import argparse
import hashlib
import json
import mimetypes
import re
import shutil
from pathlib import Path

def build(plan_file: Path, output: Path):
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    key = plan.get("publication_key")
    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9-]+:[a-z0-9-]+", key):
        raise ValueError("Invalid publication key")
    assets = plan.get("assets")
    if not isinstance(assets, list) or not 0 < len(assets) <= 30:
        raise ValueError("Expected 1-30 approved assets")
    staged = []
    seen_roles, seen_names = set(), set()
    for item in assets:
        role, src = item["role"], Path(item["source"]).expanduser().resolve()
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,50}", role) or role in seen_roles:
            raise ValueError("Invalid or duplicate role")
        seen_roles.add(role)
        if not src.is_file():
            raise ValueError(f"Missing image: {src}")
        name = src.name
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,160}", name) or ".." in name or name in seen_names:
            raise ValueError("Unsafe or duplicate filename")
        seen_names.add(name)
        mime = mimetypes.guess_type(name)[0]
        if mime not in ("image/jpeg", "image/png", "image/webp"):
            raise ValueError("Unsupported image type")
        alt, caption = item.get("alt"), item.get("caption")
        if not isinstance(alt, str) or not alt.strip() or not isinstance(caption, str) or not caption.strip():
            raise ValueError("Alt and caption are required")
        data = src.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        expected = item.get("sha256")
        if expected and expected != digest:
            raise ValueError(f"Source checksum mismatch for {role}")
        staged.append((src, data, dict(role=role, filename=name, sha256=digest, mime=mime,
                                      alt=alt, caption=caption)))
    if output.exists() and any(output.iterdir()):
        raise ValueError("Output directory must be empty to avoid stale assets")
    output.mkdir(parents=True, exist_ok=True)
    (output / "assets").mkdir()
    for src, data, asset in staged:
        (output / "assets" / asset["filename"]).write_bytes(data)
    manifest = dict(schema_version=1, publication_key=key, assets=[x[2] for x in staged])
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Prepared {len(staged)} approved assets in {output}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    build(args.plan, args.out)
