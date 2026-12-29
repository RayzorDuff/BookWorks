#!/usr/bin/env python3
from pathlib import Path
import re
import sys
from collections import defaultdict

try:
    from engine_context import collection_root
except ModuleNotFoundError:
    from shared.scripts.engine_context import collection_root

ROOT = collection_root()
PUBS = ROOT / "publications"

errors = []

for pub in sorted(PUBS.iterdir() if PUBS.is_dir() else []):
    chapters = pub / "chapters"
    if not chapters.is_dir():
        continue

    by_num = defaultdict(list)
    for path in sorted(chapters.glob("*.md")):
        m = re.match(r"^(\d{2})-", path.name)
        if m:
            by_num[m.group(1)].append(path.name)

    for num, files in sorted(by_num.items()):
        if len(files) > 1:
            errors.append(f"{pub.name}: duplicate chapter number {num}: {', '.join(files)}")

if errors:
    print("Chapter number validation errors:")
    for e in errors:
        print(f"  - {e}")
    sys.exit(1)

print("Validated chapter numbering.")
