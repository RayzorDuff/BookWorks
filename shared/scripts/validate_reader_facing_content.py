#!/usr/bin/env python3
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Iterable

import yaml

# Internal development identifiers and acquisition mechanics belong in research,
# provenance, changelogs, and commit history—not in reader-facing land atlases.
_FORBIDDEN = (
    (re.compile(r"\bIssue\s+#?\d+\b", re.IGNORECASE), "GitHub issue reference"),
    (re.compile(r"\bGitHub\b", re.IGNORECASE), "GitHub reference"),
    (re.compile(r"\bBookWorks\b", re.IGNORECASE), "BookWorks implementation reference"),
    (re.compile(r"\bAOI\b"), "internal AOI terminology"),
    (re.compile(r"\bacquisition queue\b", re.IGNORECASE), "acquisition-queue terminology"),
    (re.compile(r"\bpublic[- ]data acquisition\b", re.IGNORECASE), "acquisition-method terminology"),
    (re.compile(r"\bpublic[- ]data phase\b", re.IGNORECASE), "development-phase terminology"),
    (re.compile(r"\bprovider stack\b", re.IGNORECASE), "provider-stack terminology"),
    (re.compile(r"\bmachine[- ]acquired\b", re.IGNORECASE), "machine-acquisition terminology"),
    (re.compile(r"\bPhase\s+[A-Z](?:\d+)?\b"), "internal development phase reference"),
)

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def _visible_text(text: str) -> str:
    return _HTML_COMMENT.sub("", text)


def _rendered_files(book: dict, base: Path) -> Iterable[Path]:
    seen: set[Path] = set()
    for field in ("chapters", "appendices"):
        for rel in book.get(field, []) or []:
            path = base / str(rel)
            if path.is_file() and path not in seen:
                seen.add(path)
                yield path
    for profile in (book.get("profiles") or {}).values():
        if not isinstance(profile, dict):
            continue
        for field in ("chapters", "appendices"):
            for rel in profile.get(field, []) or []:
                path = base / str(rel)
                if path.is_file() and path not in seen:
                    seen.add(path)
                    yield path


def validate(root: Path = Path(".")) -> list[str]:
    errors: list[str] = []
    for manifest in sorted((root / "publications").glob("*/book.yml")):
        try:
            book = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        except Exception as exc:
            errors.append(f"{manifest}: could not parse manifest: {exc}")
            continue
        if book.get("type") != "land-stewardship-atlas":
            continue
        for path in _rendered_files(book, manifest.parent):
            text = _visible_text(path.read_text(encoding="utf-8"))
            for pattern, label in _FORBIDDEN:
                match = pattern.search(text)
                if not match:
                    continue
                line = text.count("\n", 0, match.start()) + 1
                errors.append(
                    f"{path.relative_to(root)}:{line}: reader-facing land atlas contains {label}: {match.group(0)!r}"
                )
    return errors


def main() -> int:
    errors = validate()
    if errors:
        print("Reader-facing content validation failed:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print("Validated reader-facing land-atlas content.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
