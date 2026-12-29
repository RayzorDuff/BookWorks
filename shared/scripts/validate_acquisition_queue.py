#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys
import yaml
from jsonschema import Draft202012Validator

try:
    from engine_context import ENGINE_ROOT, collection_root
except ModuleNotFoundError:
    from shared.scripts.engine_context import ENGINE_ROOT, collection_root

ROOT = collection_root()
QUEUE = ROOT / "research" / "acquisition-queue" / "jobs"
SCHEMA = ENGINE_ROOT / "shared" / "schemas" / "acquisition-job.schema.json"


def main() -> int:
    schema = yaml.safe_load(SCHEMA.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    errors: list[str] = []
    count = 0
    for path in sorted(QUEUE.glob("*.yml")):
        count += 1
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:
            errors.append(f"{path.relative_to(ROOT)}: {exc}")
            continue
        for error in sorted(validator.iter_errors(data), key=lambda item: list(item.path)):
            location = ".".join(str(part) for part in error.path) or "<root>"
            errors.append(f"{path.relative_to(ROOT)}:{location}: {error.message}")
    if errors:
        print("Acquisition queue validation failed:", file=sys.stderr)
        for error in errors: print(f"  - {error}", file=sys.stderr)
        return 1
    print(f"Validated {count} acquisition queue job(s).")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
