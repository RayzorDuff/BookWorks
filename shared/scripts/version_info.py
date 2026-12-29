#!/usr/bin/env python3
"""Print BookWorks framework and publication version information."""
from __future__ import annotations

import pathlib
import sys
from typing import Any

import yaml

try:
    from engine_context import ENGINE_ROOT as ROOT, collection_root
except ModuleNotFoundError:
    from shared.scripts.engine_context import ENGINE_ROOT as ROOT, collection_root


def load_yaml(path: pathlib.Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise SystemExit(f"Expected mapping in {path}")
    return data


def load_text(path: pathlib.Path) -> str | None:
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8").strip() or None


def publication_dirs() -> list[pathlib.Path]:
    pubs = collection_root() / "publications"
    if not pubs.exists():
        return []
    return sorted(p for p in pubs.iterdir() if (p / "book.yml").exists())


def main() -> int:
    version_yml = load_yaml(ROOT / "VERSION.yml")
    framework = version_yml.get("framework", {}) if isinstance(version_yml.get("framework", {}), dict) else {}
    framework_version = load_text(ROOT / "VERSION") or str(framework.get("version", "unknown"))
    framework_name = str(framework.get("name", "BookWorks"))
    framework_status = str(framework.get("status", ""))

    print(f"{framework_name}: {framework_version}" + (f" [{framework_status}]" if framework_status else ""))

    print("\nPublications:")
    found = False
    for pub_dir in publication_dirs():
        found = True
        book = load_yaml(pub_dir / "book.yml")
        slug = str(book.get("slug", pub_dir.name))
        title = str(book.get("title", slug))
        version = load_text(pub_dir / "VERSION") or str(book.get("version", "unknown"))
        status = str(book.get("status", ""))
        print(f"  - {slug}: {version}" + (f" [{status}]" if status else "") + f" — {title}")

    if not found:
        print("  (no publications found)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
