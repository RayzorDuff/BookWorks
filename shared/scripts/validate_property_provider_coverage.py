#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

import yaml
from jsonschema import Draft202012Validator

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
COVERAGE_PATH = ROOT / "research/property-enrichment/provider-coverage.yml"
SCHEMA_PATH = ENGINE_ROOT / "shared/schemas/property-provider-coverage.schema.json"
PUBLICATION_ROOT = ROOT / "publications"

SOURCE_FAMILIES = {
    "county_assessor_parcel",
    "parcel_geometry",
    "zoning_land_use",
    "water_dwr",
    "soils_ssurgo",
    "fema_flood",
    "nwi_wetlands",
    "usgs_terrain",
    "usgs_hydrography",
    "cdl_landcover",
    "naip_imagery",
    "wildfire_history",
    "private_governance",
    "gmail_correspondence",
    "recorded_ownership_history",
    "permits_code",
    "rental_licensing",
    "storm_hail",
    "insurance_claims",
    "residential_structure_details",
}
OPEN_DISPOSITIONS = {"partial", "needs_acquisition", "needs_review"}


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("coverage document must be a mapping")
    return data


def validate_coverage_document(
    data: dict[str, Any],
    *,
    coverage_path: Path = COVERAGE_PATH,
    root: Path = ROOT,
) -> list[str]:
    errors: list[str] = []
    schema = json.loads((root / "shared/schemas/property-provider-coverage.schema.json").read_text(encoding="utf-8"))
    for error in sorted(Draft202012Validator(schema).iter_errors(data), key=lambda err: list(err.absolute_path)):
        location = ".".join(str(part) for part in error.absolute_path) or "<record>"
        errors.append(f"{coverage_path}: {location}: {error.message}")

    publication_ids = {path.parent.name for path in (root / "publications").glob("*/book.yml")}
    seen_publications: set[str] = set()
    open_count = 0
    for publication in data.get("publications") or []:
        if not isinstance(publication, dict):
            continue
        publication_id = str(publication.get("publication_id") or "")
        if publication_id in seen_publications:
            errors.append(f"{coverage_path}: duplicate publication coverage {publication_id!r}")
        seen_publications.add(publication_id)
        if publication_id not in publication_ids:
            errors.append(f"{coverage_path}: publication {publication_id!r} does not resolve")

        seen_families: set[str] = set()
        for row in publication.get("coverage") or []:
            if not isinstance(row, dict):
                continue
            family = str(row.get("source_family") or "")
            if family in seen_families:
                errors.append(f"{coverage_path}: {publication_id}: duplicate source family {family!r}")
            seen_families.add(family)
            if row.get("disposition") in OPEN_DISPOSITIONS:
                open_count += 1
            for raw_path in row.get("evidence_paths") or []:
                if str(raw_path).startswith("bwasset://"):
                    continue
                evidence_path = root / str(raw_path)
                if not evidence_path.exists():
                    errors.append(
                        f"{coverage_path}: {publication_id}/{family}: evidence path {raw_path!r} does not resolve"
                    )
        missing = sorted(SOURCE_FAMILIES - seen_families)
        extra = sorted(seen_families - SOURCE_FAMILIES)
        if missing:
            errors.append(f"{coverage_path}: {publication_id}: missing source families: {', '.join(missing)}")
        if extra:
            errors.append(f"{coverage_path}: {publication_id}: unknown source families: {', '.join(extra)}")

    if data.get("status") == "complete" and open_count:
        errors.append(
            f"{coverage_path}: status is complete but {open_count} coverage row(s) remain partial/needs-acquisition/needs-review"
        )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the cross-atlas property provider coverage ledger.")
    parser.add_argument("--path", type=Path, default=COVERAGE_PATH)
    args = parser.parse_args(argv)
    try:
        data = load_yaml(args.path)
        errors = validate_coverage_document(data, coverage_path=args.path)
    except (OSError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
        print(f"Property provider coverage validation failed: {exc}", file=sys.stderr)
        return 1
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(f"Property provider coverage validation failed with {len(errors)} error(s).", file=sys.stderr)
        return 1

    rows = [row for publication in data.get("publications") or [] for row in publication.get("coverage") or []]
    open_rows = [row for row in rows if row.get("disposition") in OPEN_DISPOSITIONS]
    print(
        f"Validated property provider coverage: {len(data.get('publications') or [])} publication(s), "
        f"{len(rows)} source-family disposition(s), {len(open_rows)} open disposition(s)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
