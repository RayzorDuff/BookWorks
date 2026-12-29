#!/usr/bin/env python3
"""Validate reusable parcel-context-map configuration and generated media."""
from __future__ import annotations

import sys
import argparse
from pathlib import Path
from typing import Any

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a mapping")
    return data


def configs(book: Path | None) -> list[Path]:
    if book:
        book_dir = book if book.is_absolute() else ROOT / book
        path = book_dir / "parcel-maps.yml"
        return [path] if path.is_file() else []
    return sorted((ROOT / "publications").glob("*/parcel-maps.yml"))


def validate_config(path: Path, *, require_generated: bool) -> list[str]:
    errors: list[str] = []
    data = load_yaml(path)
    publication_id = str(data.get("publication_id") or "")
    if publication_id != path.parent.name:
        errors.append(f"{path}: publication_id must equal {path.parent.name!r}")
    defaults = data.get("defaults") or {}
    if not isinstance(defaults, dict):
        return [f"{path}: defaults must be a mapping"]
    output_directory = str(defaults.get("output_directory") or "assets/maps/parcel-context")
    if not str(defaults.get("imagery_service") or "").startswith("https://"):
        errors.append(f"{path}: defaults.imagery_service must be an https URL")
    refs = defaults.get("reference_services") or []
    if not isinstance(refs, list) or not refs:
        errors.append(f"{path}: defaults.reference_services must be a non-empty list")
    elif any(not str(item).startswith("https://") for item in refs):
        errors.append(f"{path}: every reference service must use https")
    navigation = defaults.get("navigation") or {}
    if navigation and not isinstance(navigation, dict):
        errors.append(f"{path}: defaults.navigation must be a mapping")
    elif navigation and not str(navigation.get("road_service") or "").startswith("https://"):
        errors.append(f"{path}: defaults.navigation.road_service must be an https URL")
    maps = data.get("maps") or []
    if not isinstance(maps, list) or not maps:
        errors.append(f"{path}: maps must be a non-empty list")
        return errors

    seen: set[str] = set()
    seen_numbers: set[int] = set()
    for index, record in enumerate(maps, start=1):
        if not isinstance(record, dict):
            errors.append(f"{path}: maps[{index}] must be a mapping")
            continue
        map_id = str(record.get("id") or "")
        property_id = str(record.get("property_id") or "")
        aoi_id = str(record.get("aoi_id") or "")
        if not map_id or map_id in seen:
            errors.append(f"{path}: maps[{index}] has missing/duplicate id {map_id!r}")
        seen.add(map_id)
        try:
            map_number = int(record.get("map_number") or 0)
        except (TypeError, ValueError):
            map_number = 0
        if map_number <= 0 or map_number in seen_numbers:
            errors.append(f"{path}: maps[{index}] has missing/duplicate positive map_number {map_number!r}")
        seen_numbers.add(map_number)
        property_path = ROOT / "catalogs/property-index" / f"{property_id}.yml"
        aoi_path = ROOT / "catalogs/areas-of-interest" / f"{aoi_id}.yml"
        if not property_path.is_file():
            errors.append(f"{path}: {map_id} missing property_index {property_id}")
        if not aoi_path.is_file():
            errors.append(f"{path}: {map_id} missing AOI {aoi_id}")
        output_stem = str(record.get("output_stem") or map_id)
        if require_generated:
            out = path.parent / output_directory
            targets = [out / f"{output_stem}.png"]
            if bool(defaults.get("retain_svg", False)):
                targets.append(out / f"{output_stem}.svg")
            for target in targets:
                if not target.is_file() or target.stat().st_size == 0:
                    errors.append(f"{path}: {map_id} missing generated asset {target.relative_to(ROOT)}")

    overview = data.get("overview") or {}
    if overview:
        if not isinstance(overview, dict):
            errors.append(f"{path}: overview must be a mapping")
        else:
            overview_id = str(overview.get("id") or "")
            if not overview_id:
                errors.append(f"{path}: overview.id is required")
            if not str(overview.get("basemap_service") or "").startswith("https://"):
                errors.append(f"{path}: overview.basemap_service must be an https URL")
            if require_generated:
                stem = str(overview.get("output_stem") or overview_id)
                target = path.parent / output_directory / f"{stem}.png"
                if not target.is_file() or target.stat().st_size == 0:
                    errors.append(f"{path}: overview missing generated asset {target.relative_to(ROOT)}")

    if require_generated:
        manifest = path.parent / output_directory / "parcel-context-map-manifest.yml"
        if not manifest.is_file() or manifest.stat().st_size == 0:
            errors.append(f"{path}: missing generated manifest {manifest.relative_to(ROOT)}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book", type=Path)
    parser.add_argument("--require-generated", action="store_true")
    args = parser.parse_args()
    paths = configs(args.book)
    if args.book and not paths:
        print(f"No parcel-maps.yml configured for {args.book}")
        return 0
    errors: list[str] = []
    for path in paths:
        errors.extend(validate_config(path, require_generated=args.require_generated))
    if errors:
        for error in errors:
            print(error)
        return 1
    mode = "including generated assets" if args.require_generated else "structure only"
    print(f"Validated parcel-context maps for {len(paths)} publication(s) ({mode}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
