#!/usr/bin/env python3
"""Reject executable bits on tracked documentation and data files.

The check reads working-tree modes rather than only the Git index so it works in
the normal BookWorks patch sequence (`git apply` -> scoped validation -> `git add`).
CI checkouts still reflect the committed Git modes, so the same check protects the
repository after commit.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess

try:
    from engine_context import enter_collection
except ModuleNotFoundError:
    from shared.scripts.engine_context import enter_collection

NONEXECUTABLE_SUFFIXES = {
    ".md", ".yml", ".yaml", ".json", ".txt", ".csv", ".tsv",
    ".html", ".css", ".xml", ".toml", ".ini", ".rst",
}


def tracked_paths(repo: Path = Path(".")) -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    return [Path(value.decode("utf-8")) for value in result.stdout.split(b"\0") if value]


def invalid_modes(repo: Path = Path(".")) -> list[str]:
    invalid: list[str] = []
    for relative in tracked_paths(repo):
        if relative.suffix.lower() not in NONEXECUTABLE_SUFFIXES:
            continue
        path = repo / relative
        if not path.exists() or path.is_symlink():
            continue
        if os.stat(path).st_mode & stat.S_IXUSR:
            invalid.append(relative.as_posix())
    return sorted(invalid)


def main() -> int:
    enter_collection()
    bad = invalid_modes()
    if bad:
        print("ERROR: tracked documentation/data files must not be executable:")
        for path in bad:
            print(f"  {path}")
        print("Repair with: chmod -x <files> && git add <files>")
        return 1
    print("Validated repository file modes: no executable documentation/data files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
