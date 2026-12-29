#!/usr/bin/env python3
"""Reject unapproved original source assets in protected repository directories."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

try:
    from engine_context import collection_root
except ModuleNotFoundError:
    from shared.scripts.engine_context import collection_root

DEFAULT_ROOT = collection_root()
SOURCE_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".odt", ".rtf",
    ".eml", ".msg", ".mbox", ".pst",
    ".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".heic",
    ".wav", ".mp3", ".m4a", ".flac", ".mp4", ".mov", ".avi",
    ".xls", ".xlsx", ".ods", ".csv",
    ".zip", ".7z", ".tar", ".gz",
}
BULK_ACQUISITION_LIMIT_BYTES = 25 * 1024 * 1024

PROTECTED_RELATIVE_DIRS = (
    Path("archive/correspondence"),
    Path("archive/legal"),
    Path("archive/personal-writings"),
)


def load_allowlist(path: Path) -> set[str]:
    if not path.exists():
        return set()
    entries: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        value = raw.strip()
        if value and not value.startswith("#"):
            entries.add(Path(value).as_posix())
    return entries


def find_violations(root: Path, allowlist_path: Path) -> list[str]:
    allowlist = load_allowlist(allowlist_path)
    violations: list[str] = []
    for relative_dir in PROTECTED_RELATIVE_DIRS:
        directory = root / relative_dir
        if not directory.exists():
            continue
        for path in sorted(directory.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in SOURCE_EXTENSIONS:
                continue
            relative = path.relative_to(root).as_posix()
            if relative not in allowlist:
                violations.append(relative)

    acquisition_root = root / "archive" / "acquisitions"
    if acquisition_root.exists():
        for path in sorted(acquisition_root.rglob("*")):
            if not path.is_file() or path.stat().st_size <= BULK_ACQUISITION_LIMIT_BYTES:
                continue
            relative_path = path.relative_to(root)
            if "datasets" not in relative_path.parts:
                continue
            relative = relative_path.as_posix()
            if relative not in allowlist and relative not in violations:
                violations.append(relative)
    return violations


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--allowlist", type=Path)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = args.root.expanduser().resolve()
    allowlist_path = args.allowlist or root / "shared/config/source-assets-allowlist.txt"
    violations = find_violations(root, allowlist_path)

    if violations:
        print("Unapproved original source assets found in protected repository directories:", file=sys.stderr)
        for path in violations:
            print(f"  - {path}", file=sys.stderr)
        print(
            "Move private originals and bulky acquisition datasets to an external workspace and reference them with bwasset://. "
            "Only intentionally public or test assets should be narrowly allowlisted.",
            file=sys.stderr,
        )
        return 1

    print("No unapproved source assets found in protected repository directories.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
