#!/usr/bin/env python3
"""Materialize publication-facing assets from configured BookWorks source workspaces.

A publication may declare ``external-assets.yml`` beside ``book.yml``. Each
entry maps one ``bwasset://`` source URI to a path inside the publication.
Source bytes remain external and untracked; this script verifies the declared
checksum and copies only the publication-facing materialized derivative into
an ignored assets directory before rendering.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import sys
from typing import Any

import yaml

try:
    from engine_context import collection_root, enter_collection
except ModuleNotFoundError:
    from shared.scripts.engine_context import collection_root, enter_collection
from asset_workspaces import (
    AssetResolutionError,
    AssetURIError,
    WorkspaceConfigError,
    load_asset_roots,
    resolve_asset_uri,
    resolve_verified_asset,
)

MANIFEST_NAME = "external-assets.yml"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def safe_destination(book_dir: Path, raw_destination: str) -> Path:
    if not raw_destination or raw_destination.startswith("/"):
        raise ValueError("destination must be a non-empty path relative to the publication")
    destination = (book_dir / raw_destination).resolve(strict=False)
    base = book_dir.resolve(strict=False)
    try:
        destination.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"destination escapes publication directory: {raw_destination}") from exc
    return destination


def materialize(book_dir: Path, *, config_path: Path | None = None) -> list[Path]:
    book_dir = book_dir.resolve(strict=False)
    manifest_path = book_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        return []

    manifest = load_yaml(manifest_path)
    assets = manifest.get("assets") or []
    if not isinstance(assets, list):
        raise ValueError(f"{manifest_path}: assets must be a list")

    roots = load_asset_roots(config_path)
    # Match the existing build_book CI-only external art policy. Required
    # sources remain required for ordinary builds and any configured workspace.
    ci_allow_unconfigured = (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("BOOKWORKS_CI_ALLOW_MISSING_EXTERNAL_ART") == "1"
    )
    written: list[Path] = []
    seen_destinations: set[Path] = set()

    for index, item in enumerate(assets, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{manifest_path}: asset #{index} must be a mapping")
        uri = str(item.get("source_uri") or "")
        destination = safe_destination(book_dir, str(item.get("destination") or ""))
        if destination in seen_destinations:
            raise ValueError(f"{manifest_path}: duplicate destination {destination.relative_to(book_dir)}")
        seen_destinations.add(destination)

        try:
            source = resolve_asset_uri(uri, roots)
        except (AssetURIError, WorkspaceConfigError) as exc:
            raise ValueError(f"{manifest_path}: invalid source_uri for asset #{index}: {exc}") from exc
        optional = item.get("optional", False) is True
        if source is None and optional:
            print(f"Optional publication asset unavailable (workspace not configured): {uri}")
            destination.unlink(missing_ok=True)
            continue
        if source is None and ci_allow_unconfigured:
            expected_sha = str(item.get("sha256") or "").lower()
            if len(expected_sha) != 64 or any(ch not in "0123456789abcdef" for ch in expected_sha):
                raise ValueError(f"{manifest_path}: asset #{index} must declare a 64-character sha256")
            print(f"WARNING: CI rendering check without external publication asset: {uri}", file=sys.stderr)
            destination.unlink(missing_ok=True)
            continue
        if source is None:
            workspace = uri.split("/", 3)[2] if uri.startswith("bwasset://") else "<unknown>"
            raise FileNotFoundError(
                f"External workspace {workspace!r} is not configured; cannot materialize {uri}"
            )
        expected_sha = str(item.get("sha256") or "").lower()
        if source is not None and not source.is_file():
            # Fall back to verified canonical Unicode / content-addressed extension variants
            # within the same configured workspace without rewriting manifests or archives.
            try:
                verified = resolve_verified_asset(
                    uri,
                    roots,
                    expected_sha256=expected_sha if len(expected_sha) == 64 else None,
                    require_configured=False,
                )
            except AssetResolutionError as exc:
                if exc.reason in {"ambiguous_match", "unsafe_path"}:
                    raise ValueError(f"{manifest_path}: {exc}") from exc
                if exc.reason == "hash_mismatch" and not optional:
                    raise ValueError(f"Checksum mismatch for {uri}: {exc}") from exc
            else:
                if verified is not None:
                    source = verified.resolved_path

        if not source.is_file() and optional:
            print(f"Optional publication asset unavailable (source not found): {uri}")
            destination.unlink(missing_ok=True)
            continue
        if not source.is_file():
            raise FileNotFoundError(f"External publication asset is unavailable: {uri} -> {source}")

        if len(expected_sha) != 64:
            raise ValueError(f"{manifest_path}: asset #{index} must declare a 64-character sha256")
        actual_sha = sha256_file(source)
        if actual_sha != expected_sha:
            # Canva fetch updates the working source, but approval pins a
            # specific edition. Never silently promote the new PNG.
            if optional and destination.is_file() and sha256_file(destination) == expected_sha:
                print(f"Optional source changed; retaining approved materialized asset: {uri}")
                written.append(destination)
                continue
            if optional:
                # Earlier approved exports may be preserved by the Canva
                # fetcher in its revision archive.
                revisions = source.parent / "revisions"
                approved = next(
                    (p for p in sorted(revisions.glob("*/" + source.name))
                     if p.is_file() and sha256_file(p) == expected_sha),
                    None,
                ) if revisions.is_dir() else None
                if approved is not None:
                    source = approved
                    print(f"Using pinned approved Canva revision for {uri}")
                else:
                    destination.unlink(missing_ok=True)
                    print(f"Optional source differs from approved SHA and approved revision is unavailable: {uri}")
                    continue
            else:
                raise ValueError(
                    f"Checksum mismatch for {uri}: expected {expected_sha}, got {actual_sha}"
                )

        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            display_destination = destination.relative_to(collection_root())
        except ValueError:
            display_destination = destination
        if destination.is_file() and sha256_file(destination) == expected_sha:
            print(f"Materialized publication asset already current: {display_destination}")
            written.append(destination)
            continue
        shutil.copy2(source, destination)
        print(f"Materialized publication asset: {display_destination}")
        written.append(destination)

    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book_dir", type=Path)
    parser.add_argument("--config", type=Path, help="Optional asset-workspace config override")
    args = parser.parse_args()
    if args.config:
        args.config = args.config.resolve()
    try:
        _, relative_book = enter_collection(args.book_dir)
        args.book_dir = Path(relative_book)
        written = materialize(args.book_dir, config_path=args.config)
    except (OSError, ValueError, AssetURIError, WorkspaceConfigError) as exc:
        print(f"Publication asset materialization failed: {exc}", file=sys.stderr)
        return 2
    if written:
        print(f"Materialized {len(written)} publication asset(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
