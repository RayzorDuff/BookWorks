#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from shared.property_discovery import owner_snapshot_records

HISTORY_ROOT = ROOT / "catalogs" / "property-ownership-histories"

def main() -> int:
    parser = argparse.ArgumentParser(description="Build a dated property-owner snapshot from reviewed ownership histories.")
    parser.add_argument("--as-of", required=True, dest="as_of_date")
    parser.add_argument("--owner-id", action="append", default=[])
    parser.add_argument("--out")
    args = parser.parse_args()
    histories = []
    for path in sorted(HISTORY_ROOT.glob("*.yml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if data.get("record_type") == "property_ownership_history" and (data.get("review") or {}).get("state") != "excluded":
            histories.append(data)
    records = owner_snapshot_records(histories, as_of_date=args.as_of_date, owner_ids=args.owner_id or None)
    output = {
        "record_type": "property_owner_snapshot",
        "as_of_date": args.as_of_date,
        "owner_ids": args.owner_id,
        "property_count": len(records),
        "properties": [{
            "ownership_history_id": row["id"],
            "property_index_id": (row.get("property") or {}).get("property_index_id"),
            "candidate_id": (row.get("property") or {}).get("candidate_id"),
            "property_address": (row.get("property") or {}).get("property_address"),
            "identifiers": (row.get("property") or {}).get("identifiers") or {},
            "owners": row.get("owners") or [],
            "matching_intervals": row.get("matching_intervals") or [],
            "confidence": row.get("confidence"),
        } for row in records],
        "limitations": [
            "The snapshot includes only ownership histories currently represented in BookWorks.",
            "Absence from this snapshot is not proof that an owner held no other property on the date.",
        ],
    }
    rendered = yaml.safe_dump(output, sort_keys=False, allow_unicode=True)
    if args.out:
        target = Path(args.out).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
