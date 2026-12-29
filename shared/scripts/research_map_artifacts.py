#!/usr/bin/env python3
"""Archive or materialize generated research-map media through BookWorksArtifacts."""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root, scoped_artifact_root  # noqa: E402

ROOT = collection_root()
EXT = {".png", ".svg"}


def artifact_root(override: str | None = None) -> Path:
    if override:
        return Path(override).expanduser() / "research-maps"
    config = ROOT / ".bookworks.local.yml"
    if not config.exists():
        raise ValueError(".bookworks.local.yml is required when --archive-root is not supplied")
    data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    raw = scoped_artifact_root(data, ROOT)
    if not raw:
        raise ValueError("artifact_root is required in .bookworks.local.yml")
    return Path(raw).expanduser() / "research-maps"


def sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def generated_maps() -> list[Path]:
    return sorted(
        path
        for path in (ROOT / "research").glob("**/maps/*")
        if path.is_file() and path.suffix.lower() in EXT
    )


def archive(remove: bool, override: str | None = None) -> int:
    root = artifact_root(override)
    files = generated_maps()
    total = 0
    created = 0
    unchanged = 0
    revised = 0
    for src in files:
        rel = src.relative_to(ROOT / "research")
        dst = root / rel
        total += src.stat().st_size
        digest = sha(src)
        if dst.exists():
            archived_digest = sha(dst)
            if dst.stat().st_size == src.stat().st_size and archived_digest == digest:
                unchanged += 1
            else:
                revision = root / "_versions" / rel.parent / src.name / f"{archived_digest}{src.suffix.lower()}"
                revision.parent.mkdir(parents=True, exist_ok=True)
                if not revision.exists():
                    shutil.copy2(dst, revision)
                elif sha(revision) != archived_digest:
                    raise ValueError(f"conflicting archived map revision: {revision}")
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                revised += 1
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            created += 1
        if remove:
            src.unlink()
    print(
        f"Archived {len(files)} generated research map(s), {total / 1048576:.2f} MiB, under {root} "
        f"({created} new, {revised} revised, {unchanged} unchanged)."
    )
    return 0


def materialize(override: str | None = None) -> int:
    root = artifact_root(override)
    count = 0
    if not root.exists():
        print(f"No research-map artifact archive at {root}", file=sys.stderr)
        return 2
    for src in root.rglob("*"):
        if not src.is_file() or src.suffix.lower() not in EXT:
            continue
        if "_versions" in src.relative_to(root).parts:
            continue
        dst = ROOT / "research" / src.relative_to(root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        count += 1
    print(f"Materialized {count} research map(s).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["archive", "materialize"])
    parser.add_argument("--remove", action="store_true")
    parser.add_argument(
        "--archive-root",
        help="BookWorksArtifacts root override; research maps are stored beneath research-maps/.",
    )
    args = parser.parse_args()
    if args.command == "archive":
        return archive(args.remove, args.archive_root)
    return materialize(args.archive_root)


if __name__ == "__main__":
    raise SystemExit(main())
