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
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from shared.property_discovery import candidate_identity_keys, reconcile_property_candidates

DEFAULT_ROOT = Path("catalogs/property-candidates")
SCHEMA_PATH = Path("shared/schemas/property-candidate.schema.json")


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: candidate must be a YAML mapping")
    return data


def validate(data: dict[str, Any]) -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda error: list(error.absolute_path))
    if errors:
        detail = "; ".join(error.message for error in errors[:8])
        raise ValueError(f"candidate does not satisfy property-candidate schema: {detail}")


def find_existing(root: Path, incoming: dict[str, Any]) -> Path | None:
    incoming_keys = set(candidate_identity_keys(incoming))
    matches: list[Path] = []
    for path in sorted(root.glob("*.yml")):
        existing = load_yaml(path)
        if incoming_keys & set(candidate_identity_keys(existing)):
            matches.append(path)
    if len(matches) > 1:
        raise ValueError(f"candidate identity already overlaps multiple inventory records: {', '.join(map(str, matches))}")
    return matches[0] if matches else None


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile one normalized owner-discovered property candidate into the persistent inventory.")
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--inventory-root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args()

    try:
        incoming = load_yaml(args.candidate)
        validate(incoming)
        args.inventory_root.mkdir(parents=True, exist_ok=True)
        existing_path = find_existing(args.inventory_root, incoming)
        if existing_path:
            result = reconcile_property_candidates(load_yaml(existing_path), incoming)
            result["id"] = existing_path.stem
            target = existing_path
            action = "reconciled"
        else:
            result = incoming
            target = args.inventory_root / f"{incoming['id']}.yml"
            if target.exists():
                raise ValueError(f"refusing to replace existing non-matching candidate: {target}")
            action = "created"
        validate(result)
        target.write_text(yaml.safe_dump(result, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
    except (OSError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
        print(f"Property candidate reconciliation failed: {exc}", file=sys.stderr)
        return 1

    print(f"{action}: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
