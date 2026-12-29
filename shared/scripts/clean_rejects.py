#!/usr/bin/env python3
from pathlib import Path

ROOT = Path.cwd()
PATTERNS = ("*.rej", "*.orig")

removed = []
for pattern in PATTERNS:
    for path in ROOT.rglob(pattern):
        if ".git" in path.parts or ".venv" in path.parts:
            continue
        path.unlink()
        removed.append(path)

if removed:
    print("Removed patch artifact files:")
    for path in removed:
        print(f"  {path}")
else:
    print("No .rej or .orig files found.")
