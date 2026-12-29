#!/usr/bin/env python3
"""Create conservative, local county-property acquisition records.

This command deliberately does not scrape county websites. It prepares an auditable
search record, a human-review worksheet, and—when a parcel or account identifier is
provided—a draft canonical property-index record.
"""
from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import re
import sys
from typing import Any

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
COUNTY_ROOT = ROOT / "archive" / "county"
PROPERTY_INDEX_ROOT = ROOT / "catalogs" / "property-index"


def slugify(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-") or "search"


def normalize_identifier(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.strip().lower())


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def write_new(path: Path, content: str) -> bool:
    if path.exists():
        print(f"Exists, not overwritten: {path.relative_to(ROOT)}")
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    print(f"Created: {path.relative_to(ROOT)}")
    return True


def dump_yaml(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create local county property-acquisition stubs without scraping public sites."
    )
    parser.add_argument("--county", required=True, help="County slug, such as weld or larimer")
    parser.add_argument("--owner", required=True, help="Owner name/search term")
    parser.add_argument("--parcel", help="Optional county parcel number")
    parser.add_argument("--account", help="Optional county account/schedule number")
    parser.add_argument("--address", help="Optional situs address")
    parser.add_argument(
        "--boundary-status",
        default="out_of_boundary",
        choices=("in_boundary", "related", "historical", "out_of_boundary"),
        help="Initial atlas boundary classification for an identified property",
    )
    parser.add_argument("--publication", action="append", default=[], help="Related publication slug")
    parser.add_argument("--as-of", default=date.today().isoformat(), help="Acquisition date (YYYY-MM-DD)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    county = slugify(args.county)
    county_dir = COUNTY_ROOT / county
    metadata_path = county_dir / "metadata.yml"

    if not metadata_path.exists():
        supported = sorted(p.name for p in COUNTY_ROOT.iterdir() if (p / "metadata.yml").exists())
        print(
            f"Unsupported or uninitialized county '{county}'. Supported counties: {', '.join(supported)}",
            file=sys.stderr,
        )
        return 2

    try:
        county_metadata = load_yaml(metadata_path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"Unable to load county metadata: {exc}", file=sys.stderr)
        return 2

    owner_slug = slugify(args.owner)
    search_key = f"{args.as_of}_owner-{owner_slug}"
    note_path = county_dir / "acquisition-notes" / f"{search_key}.yml"
    worksheet_path = county_dir / "search-results" / f"{search_key}.md"

    identifiers = {"parcel": args.parcel, "account": args.account}
    acquisition = {
        "record_type": "county_acquisition",
        "county": county,
        "county_display_name": county_metadata.get("county_display_name", county.title()),
        "state": county_metadata.get("state", "Colorado"),
        "search_date": args.as_of,
        "search_terms": {
            "owner": args.owner,
            "parcel": args.parcel,
            "account": args.account,
            "address": args.address,
        },
        "method": "manual_public_records_search",
        "automation": "stub_only_no_network_requests",
        "status": "pending_manual_search",
        "results": [],
        "next_steps": [
            "Open the county assessor/property-search source described in county metadata.",
            "Search all reasonable owner-name variants.",
            "Save search results or screenshots under search-results/.",
            "Save full parcel/account reports under property-reports/.",
            "Update this acquisition record with findings and source paths.",
            "Review any generated property-index stub before promoting it beyond draft status.",
        ],
    }
    write_new(note_path, dump_yaml(acquisition))

    worksheet = f"""# County property search: {args.owner}

- County: {county_metadata.get('county_display_name', county.title())}
- State: {county_metadata.get('state', 'Colorado')}
- Search date: {args.as_of}
- Owner query: `{args.owner}`
- Parcel supplied: `{args.parcel or 'none'}`
- Account supplied: `{args.account or 'none'}`
- Address supplied: `{args.address or 'none'}`

## Search policy

This worksheet records a manual public-records search. `county-sync` does not scrape or query the county website.

## Owner-name variants checked

- [ ] {args.owner}
- [ ] Reversed surname/given-name form
- [ ] Middle-initial variant
- [ ] Joint-owner variant

## Results

Record each result with parcel/account identifier, situs address, current owner, and archived source path.

## Follow-up

- [ ] Save search result evidence under `archive/county/{county}/search-results/`.
- [ ] Save property reports under `archive/county/{county}/property-reports/`.
- [ ] Update the acquisition YAML status and results.
- [ ] Review or create canonical property-index records.
"""
    write_new(worksheet_path, worksheet)

    stable_identifier = args.parcel or args.account
    if stable_identifier:
        canonical_id = f"{county}-{normalize_identifier(stable_identifier)}"
        property_path = PROPERTY_INDEX_ROOT / f"{canonical_id}.yml"
        property_record = {
            "id": canonical_id,
            "record_type": "property_index",
            "title": args.address or f"{county_metadata.get('county_display_name', county.title())} property {stable_identifier}",
            "status": "draft",
            "confidence": "low",
            "summary": "Draft property-index stub created for manual county-record acquisition.",
            "sources": [
                {
                    "path": str(note_path.relative_to(ROOT)),
                    "description": "County acquisition record created before manual source review.",
                    "source_type": "acquisition_stub",
                    "last_verified": args.as_of,
                }
            ],
            "facts": {
                "property_id": canonical_id,
                "county": county_metadata.get("county_display_name", county.title()),
                "state": county_metadata.get("state", "Colorado"),
                "parcel_number": args.parcel,
                "account_number": args.account,
                "situs_address": args.address,
                "current_status": "unverified_search_candidate",
                "boundary_status": args.boundary_status,
                "publications": args.publication,
                "owner_search_terms": [args.owner],
            },
            "extraction": {
                "status": "not_started",
                "method": "county_sync_stub",
                "extracted_by": "county_sync.py",
                "extracted_date": args.as_of,
                "verified_by": None,
                "verified_date": None,
                "source_paths": [str(note_path.relative_to(ROOT))],
                "limitations": [
                    "No county source was queried automatically.",
                    "Ownership, address, classification, and parcel details require manual verification.",
                ],
            },
            "open_questions": [
                "Does the county owner search confirm this property and ownership name?",
                "What full property report and recorded-document sources support the record?",
            ],
            "review_notes": ["Do not treat this stub as a verified property match."],
        }
        write_new(property_path, dump_yaml(property_record))
    else:
        print("No parcel/account supplied; no property-index stub created.")

    print("County acquisition stub complete. Perform the county search manually and update the records.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
