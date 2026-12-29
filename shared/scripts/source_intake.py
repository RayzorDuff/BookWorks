#!/usr/bin/env python3
"""Create a canonical source-document record without modifying the source file."""
from __future__ import annotations

import argparse
from datetime import date
import hashlib
import mimetypes
from pathlib import Path
import re
import sys
from typing import Any

import yaml

from asset_workspaces import (
    AssetURIError,
    WorkspaceConfigError,
    asset_uri,
    load_asset_roots,
    resolve_asset_uri,
)

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
CATALOG_ROOT = ROOT / "catalogs" / "source-documents"


def slugify(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-") or "source-document"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def display_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(resolved)


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def duplicate_records(checksum: str) -> list[Path]:
    matches: list[Path] = []
    for record_path in sorted(CATALOG_ROOT.glob("*.yml")):
        try:
            data = load_yaml(record_path)
        except (OSError, ValueError, yaml.YAMLError):
            continue
        location = data.get("source") if isinstance(data.get("source"), dict) else data.get("asset")
        if isinstance(location, dict) and location.get("sha256") == checksum:
            matches.append(record_path)
    return matches


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Inventory an existing source file without moving, editing, or overwriting it."
    )
    parser.add_argument("--source", required=True, help="Existing local source file")
    parser.add_argument("--workspace", help="Configured external asset workspace name")
    parser.add_argument("--asset-path", help="Portable path relative to the external workspace root")
    parser.add_argument("--id", dest="document_id", help="Stable canonical ID; defaults from filename")
    parser.add_argument("--title", help="Display title; defaults from filename")
    parser.add_argument("--document-type", default="unknown", help="Domain-neutral source type")
    parser.add_argument("--document-date", help="Date represented by the document")
    parser.add_argument("--received-date")
    parser.add_argument("--acquired-date", default=date.today().isoformat())
    parser.add_argument("--publication", action="append", default=[], help="Associated publication slug")
    parser.add_argument(
        "--sensitivity",
        choices=("public", "ordinary", "sensitive", "restricted"),
        default="ordinary",
    )
    parser.add_argument(
        "--render-policy",
        choices=("normal", "metadata_only", "derived_only", "never_render"),
        default="normal",
        help="Reader-facing rendering policy for the source record",
    )
    parser.add_argument("--acquired-from", help="Source system, agency, person, or URL description")
    parser.add_argument("--allow-duplicate", action="store_true", help="Allow another record for the same bytes")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if bool(args.workspace) != bool(args.asset_path):
        print("--workspace and --asset-path must be supplied together", file=sys.stderr)
        return 2

    source_path = Path(args.source).expanduser()
    if not source_path.is_absolute():
        source_path = ROOT / source_path
    source_path = source_path.resolve()

    if not source_path.exists():
        print(f"Source does not exist: {source_path}", file=sys.stderr)
        return 2
    if not source_path.is_file():
        print(f"Source is not a file: {source_path}", file=sys.stderr)
        return 2

    logical_uri: str | None = None
    if args.workspace:
        try:
            roots = load_asset_roots()
            logical_uri = asset_uri(args.workspace, args.asset_path)
            resolved_asset = resolve_asset_uri(logical_uri, roots)
        except (WorkspaceConfigError, AssetURIError) as exc:
            print(f"External asset configuration error: {exc}", file=sys.stderr)
            return 2
        if resolved_asset is None:
            print(f"Workspace is not configured: {args.workspace}", file=sys.stderr)
            return 2
        if source_path != resolved_asset.resolve(strict=False):
            print(
                "SOURCE must resolve to the file identified by WORKSPACE and ASSET_PATH:\n"
                f"  source: {source_path}\n  asset:  {resolved_asset}",
                file=sys.stderr,
            )
            return 2

    checksum = sha256_file(source_path)
    duplicates = duplicate_records(checksum)
    if duplicates and not args.allow_duplicate:
        print("A source-document record already has this SHA-256 checksum:", file=sys.stderr)
        for duplicate in duplicates:
            print(f"  - {duplicate.relative_to(ROOT)}", file=sys.stderr)
        print("Use --allow-duplicate only when a distinct canonical record is intentional.", file=sys.stderr)
        return 3

    document_id = slugify(args.document_id or source_path.stem)
    output_path = CATALOG_ROOT / f"{document_id}.yml"
    if output_path.exists():
        print(f"Catalog record exists, not overwritten: {output_path.relative_to(ROOT)}", file=sys.stderr)
        return 4

    media_type = mimetypes.guess_type(source_path.name)[0] or "application/octet-stream"
    source_ref = logical_uri or display_path(source_path)
    location_key = "asset" if logical_uri else "source"
    location = {
        ("uri" if logical_uri else "path"): source_ref,
        "original_filename": source_path.name,
        "media_type": media_type,
        "format": source_path.suffix.lower().lstrip(".") or None,
        "size_bytes": source_path.stat().st_size,
        "sha256": checksum,
    }
    record = {
        "id": document_id,
        "record_type": "source_document",
        "title": args.title or source_path.stem.replace("_", " ").replace("-", " ").strip(),
        "status": "draft",
        "confidence": "high",
        "summary": "Canonical inventory record created from an existing source file.",
        location_key: location,
        "facts": {
            "document_type": args.document_type,
            "document_date": args.document_date,
            "received_date": args.received_date,
            "acquired_date": args.acquired_date,
            "filing_date": None,
            "execution_date": None,
            "effective_date": None,
            "hearing_date": None,
            "service_date": None,
            "publication_date": None,
            "creator_entity_ids": [],
            "sender_entity_ids": [],
            "recipient_entity_ids": [],
            "issuing_body_entity_ids": [],
            "publication_ids": args.publication,
            "related_document_ids": [],
        },
        "privacy": {"sensitivity": args.sensitivity, "render_policy": args.render_policy, "notes": []},
        "provenance": {
            "intake_method": "source_intake.py",
            "intake_date": date.today().isoformat(),
            "acquired_from": args.acquired_from,
            "notes": ["The intake command did not modify or copy the original source file."],
        },
        "extraction": {
            "status": "source_collected",
            "method": "not_started",
            "extracted_by": None,
            "extracted_date": None,
            "verified_by": None,
            "verified_date": None,
            "source_paths": [source_ref],
            "limitations": [],
        },
        "open_questions": [],
        "review_notes": [],
    }

    CATALOG_ROOT.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        yaml.safe_dump(record, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    print(f"Created: {output_path.relative_to(ROOT)}")
    if logical_uri:
        print(f"External source preserved in place: {logical_uri}")
    else:
        print(f"Source preserved in place: {source_ref}")
    print(f"SHA-256: {checksum}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
