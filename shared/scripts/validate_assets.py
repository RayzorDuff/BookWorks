#!/usr/bin/env python3
"""Strictly verify every external source asset referenced by BookWorks."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
from typing import Any

import yaml

from asset_workspaces import AssetURIError, WorkspaceConfigError, load_asset_roots, resolve_asset_uri

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
CATALOG_ROOT = ROOT / "catalogs" / "source-documents"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("record must be a YAML mapping")
    return data


def main() -> int:
    try:
        roots = load_asset_roots()
    except WorkspaceConfigError as exc:
        print(f"Asset validation error: {exc}", file=sys.stderr)
        return 1

    errors: list[str] = []
    checked = 0
    for record_path in sorted(CATALOG_ROOT.glob("*.yml")):
        try:
            record = load_yaml(record_path)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            errors.append(f"{record_path.relative_to(ROOT)}: {exc}")
            continue
        asset = record.get("asset")
        if not isinstance(asset, dict):
            continue
        uri = asset.get("uri")
        if not isinstance(uri, str):
            errors.append(f"{record_path.relative_to(ROOT)}: asset.uri is required")
            continue
        try:
            resolved = resolve_asset_uri(uri, roots)
        except AssetURIError as exc:
            errors.append(f"{record_path.relative_to(ROOT)}: {exc}")
            continue
        if resolved is None:
            errors.append(f"{record_path.relative_to(ROOT)}: workspace is not configured for {uri}")
            continue
        if not resolved.exists():
            errors.append(f"{record_path.relative_to(ROOT)}: external asset does not exist: {uri}")
            continue
        if not resolved.is_file():
            errors.append(f"{record_path.relative_to(ROOT)}: external asset is not a file: {uri}")
            continue
        checked += 1
        expected_size = asset.get("size_bytes")
        if isinstance(expected_size, int) and resolved.stat().st_size != expected_size:
            errors.append(f"{record_path.relative_to(ROOT)}: asset.size_bytes does not match {uri}")
        expected_checksum = asset.get("sha256")
        if isinstance(expected_checksum, str) and sha256_file(resolved) != expected_checksum:
            errors.append(f"{record_path.relative_to(ROOT)}: asset.sha256 does not match {uri}")

    if errors:
        print("Asset validation errors:", file=sys.stderr)
        print("\n".join(f"  - {error}" for error in errors), file=sys.stderr)
        return 1
    print(f"Validated {checked} external source asset(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
