#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from typing import Any

import yaml

from asset_workspaces import (
    AssetResolutionError,
    AssetURIError,
    WorkspaceConfigError,
    load_asset_roots,
    resolve_asset_uri,
    resolve_verified_asset,
)
try:
    from engine_context import engine_path, enter_collection
except ModuleNotFoundError:
    from shared.scripts.engine_context import engine_path, enter_collection


MANIFEST_NAME = "external-assets.yml"


def load_manifest(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def unavailable_external_assets(book_dir: Path, roots: dict[str, Path]) -> list[str]:
    """Return external publication assets unavailable in this environment.

    Aggregate builds run in environments such as GitHub Actions where private,
    machine-local source workspaces are intentionally not mounted.  A direct
    ``build-book`` remains strict and materializes/verifies every declared
    external asset; the aggregate build skips only publications whose declared
    source bytes are unavailable in the current environment.
    """
    manifest_path = book_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        return []

    manifest = load_manifest(manifest_path)
    assets = manifest.get("assets") or []
    if not isinstance(assets, list):
        raise ValueError(f"{manifest_path}: assets must be a list")

    missing: list[str] = []
    for index, item in enumerate(assets, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{manifest_path}: asset #{index} must be a mapping")
        uri = str(item.get("source_uri") or "")
        expected_sha = item.get("sha256")
        try:
            source = resolve_asset_uri(uri, roots)
            if source is not None and not source.is_file():
                try:
                    verified = resolve_verified_asset(
                        uri,
                        roots,
                        expected_sha256=(
                            str(expected_sha).lower()
                            if isinstance(expected_sha, str) and len(expected_sha) == 64
                            else None
                        ),
                        require_configured=False,
                    )
                    if verified is not None:
                        source = verified.resolved_path
                except AssetResolutionError as exc:
                    if exc.reason in {"ambiguous_match", "unsafe_path"}:
                        raise ValueError(
                            f"{manifest_path}: asset #{index}: {exc}"
                        ) from exc
        except (AssetURIError, WorkspaceConfigError) as exc:
            raise ValueError(
                f"{manifest_path}: invalid source_uri for asset #{index}: {exc}"
            ) from exc
        if (source is None or not source.is_file()) and item.get("optional") is not True:
            missing.append(uri)
    return missing



def unavailable_private_markdown(book_dir: Path, roots: dict[str, Path]) -> list[str]:
    """Find required private generated inputs unavailable to an aggregate build.

    Profile-specific generated_content can override the publication-level map.
    Direct single-publication builds remain strict; aggregate builds skip a
    publication rather than trying to render placeholder private financial data.
    """
    data = load_manifest(book_dir / "book.yml")
    profiles = data.get("profiles") or {}
    if not isinstance(profiles, dict):
        raise ValueError(f"{book_dir / 'book.yml'}: profiles must be a mapping")
    missing: set[str] = set()
    for profile in [None, *profiles.values()]:
        if profile is not None and not isinstance(profile, dict):
            raise ValueError(f"{book_dir / 'book.yml'}: each profile must be a mapping")
        generated = (profile or data).get("generated_content", {}) or {}
        if not isinstance(generated, dict):
            raise ValueError(f"{book_dir / 'book.yml'}: generated_content must be a mapping")
        for key, config in generated.items():
            if not isinstance(config, dict) or config.get("renderer") != "private_markdown":
                continue
            if config.get("required", True) is not True:
                continue
            workspace, relative_path = config.get("workspace"), config.get("path")
            if not isinstance(workspace, str) or not isinstance(relative_path, str):
                raise ValueError(f"{book_dir / 'book.yml'}: {key} requires workspace and path")
            try:
                uri = f"bwasset://{workspace}/{relative_path}"
                resolved = resolve_asset_uri(uri, roots)
            except (AssetURIError, WorkspaceConfigError) as exc:
                raise ValueError(f"{book_dir / 'book.yml'}: invalid private source {key}: {exc}") from exc
            if resolved is None or not resolved.is_file():
                missing.add(uri)
    return sorted(missing)



def unavailable_private_cover_logo(book_dir: Path, roots: dict[str, Path]) -> list[str]:
    """Skip aggregate builds lacking an explicitly declared private cover logo.

    Direct build-book remains strict and verifies the logo checksum whenever
    the private source is present. Do not substitute an unverified image.
    """
    data = load_manifest(book_dir / "book.yml")
    logo = (data.get("presentation") or {}).get("cover_logo")
    if not isinstance(logo, str) or not logo.startswith("bookworks-source:"):
        return []
    relative = logo.removeprefix("bookworks-source:")
    workspace, separator, path = relative.partition("/")
    if not separator:
        raise ValueError(f"{book_dir / 'book.yml'}: invalid cover_logo source URI")
    uri = f"bwasset://{workspace}/{path}"
    try:
        source = resolve_asset_uri(uri, roots)
    except (AssetURIError, WorkspaceConfigError) as exc:
        raise ValueError(f"{book_dir / 'book.yml'}: invalid cover_logo: {exc}") from exc
    return [uri] if source is None or not source.is_file() else []

def main() -> int:
    enter_collection()
    roots = load_asset_roots()
    skipped: list[tuple[Path, list[str]]] = []

    for yml in sorted(Path("publications").glob("*/book.yml")):
        book_dir = yml.parent
        missing = unavailable_external_assets(book_dir, roots)
        missing.extend(unavailable_private_markdown(book_dir, roots))
        missing.extend(unavailable_private_cover_logo(book_dir, roots))
        if missing:
            skipped.append((book_dir, missing))
            print(
                f"Skipping {book_dir}: {len(missing)} required external source(s) "
                "are unavailable in this environment."
            )
            continue
        print(f"Building {book_dir}")
        subprocess.check_call(
            [sys.executable, str(engine_path("shared/scripts/build_book.py")), str(book_dir)]
        )

    if skipped:
        print("Skipped publications requiring unavailable external source workspaces:")
        for book_dir, missing in skipped:
            print(f"  - {book_dir}: {len(missing)} missing external asset(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
