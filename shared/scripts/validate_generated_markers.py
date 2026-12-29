#!/usr/bin/env python3
from pathlib import Path
import re
import sys

try:
    from engine_context import enter_collection
except ModuleNotFoundError:
    from shared.scripts.engine_context import enter_collection

ROOT, _ = enter_collection()
errors = []
legacy_marker = re.compile(r"<!--\s*BOOKWORKS_GENERATED:\s*([a-zA-Z0-9_-]+)\s*-->")
begin_marker = re.compile(r"<!--\s*BEGIN\s+BOOKWORKS_GENERATED:\s*([a-zA-Z0-9_-]+)\s*-->")
end_marker = re.compile(r"<!--\s*END\s+BOOKWORKS_GENERATED\s*-->")

for chapter in ROOT.glob("publications/*/chapters/*.md"):
    text = chapter.read_text(encoding="utf-8")
    legacy_count = len(legacy_marker.findall(text))
    begin_count = len(begin_marker.findall(text))
    end_count = len(end_marker.findall(text))

    # BookWorks supports two marker styles:
    # 1. Legacy single-line replacement marker:
    #    <!-- BOOKWORKS_GENERATED: parcels -->
    # 2. Optional paired block marker:
    #    <!-- BEGIN BOOKWORKS_GENERATED: parcels --> ... <!-- END BOOKWORKS_GENERATED -->
    # Legacy markers do not require an end marker.
    if begin_count != end_count:
        errors.append(
            f"{chapter}: paired generated marker mismatch "
            f"({begin_count} begin, {end_count} end; {legacy_count} legacy single-line)"
        )

if errors:
    print("Generated marker validation errors:")
    for err in errors:
        print(f"  - {err}")
    sys.exit(1)

print("Validated generated content markers.")
