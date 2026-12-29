#!/usr/bin/env python3
"""Bundle an existing BookWorks WordPress JSON payload and optional approved media.

Creates a portable ZIP with checksums. No WordPress writes or publication.
"""
import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path

def bundle(payload_path: Path, output: Path, media_dir=None):
    payload = payload_path.read_bytes()
    data = json.loads(payload)
    key = data["publication_id"] + ":" + data["profile"]
    if not re.fullmatch(r"[a-z0-9-]+:[a-z0-9-]+", key):
        raise ValueError("Invalid publication key")
    if hashlib.sha256(data["html"].encode("utf-8")).hexdigest() != data["html_sha256"]:
        raise ValueError("Payload HTML checksum mismatch")
    files = {"publication.json": payload}
    if media_dir is not None:
        media_dir = Path(media_dir)
        manifest = (media_dir / "manifest.json").read_bytes()
        parsed = json.loads(manifest)
        if parsed.get("schema_version") != 1 or parsed.get("publication_key") != key:
            raise ValueError("Media manifest does not match publication")
        files["media/manifest.json"] = manifest
        for asset in parsed["assets"]:
            name = asset["filename"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,160}", name) or ".." in name:
                raise ValueError("Invalid media filename")
            path = media_dir / "assets" / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("Missing or linked media asset")
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != asset["sha256"]:
                raise ValueError("Media checksum mismatch")
            entry = "media/assets/" + name
            if entry in files:
                raise ValueError("Duplicate media filename")
            files[entry] = raw
    manifest = {
        "schema_version": 1,
        "publication_key": key,
        "files": {name: hashlib.sha256(raw).hexdigest() for name, raw in sorted(files.items())},
    }
    files["deployment.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, raw in sorted(files.items()):
            zf.writestr(name, raw)
    print(f"Created {output}: {key}, {len(files)} files")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--payload", type=Path, required=True)
    p.add_argument("--media-package", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    bundle(a.payload, a.out, a.media_package)
