#!/usr/bin/env python3
"""Move tracked provider-acquisition payloads into the external public-data workspace.

The migration keeps acquisition jobs and source-document IDs stable. Artifact references
become ``bwasset://property-public-data/acquisitions/...`` URIs and source-document
records use their ``asset`` block instead of a tracked ``source.path``.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
ARCHIVE_PREFIX = "archive/acquisitions/"
WORKSPACE = "property-public-data"

sys.path.insert(0, str(ENGINE_ROOT / "shared"))
from scripts.asset_workspaces import asset_uri, load_asset_roots  # noqa: E402


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def dump_yaml(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tracked_files() -> list[Path]:
    proc = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, check=True, stdout=subprocess.PIPE
    )
    return [ROOT / item.decode("utf-8") for item in proc.stdout.split(b"\0") if item]


def build_mapping() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for job_path in sorted((ROOT / "research/acquisition-queue/jobs").glob("*.yml")):
        job = load_yaml(job_path)
        for artifact in job.get("artifacts") or []:
            if not isinstance(artifact, dict):
                continue
            old = str(artifact.get("path") or "").strip()
            if not old.startswith(ARCHIVE_PREFIX):
                continue
            relative = old[len(ARCHIVE_PREFIX):]
            mapping[old] = asset_uri(WORKSPACE, f"acquisitions/{relative}")
    return mapping


def destination_for(old: str, workspace_root: Path) -> Path:
    relative = old[len(ARCHIVE_PREFIX):]
    return workspace_root / "acquisitions" / Path(relative)


def verify_or_copy(source: Path, destination: Path, expected_sha256: str, apply: bool) -> None:
    if destination.exists():
        if destination.stat().st_size != source.stat().st_size or sha256(destination) != expected_sha256:
            raise ValueError(f"External destination conflicts with tracked source: {destination}")
        return
    if not apply:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(destination.name + ".bookworks-copying")
    shutil.copy2(source, temp)
    if temp.stat().st_size != source.stat().st_size or sha256(temp) != expected_sha256:
        temp.unlink(missing_ok=True)
        raise ValueError(f"Copied artifact failed checksum verification: {source}")
    temp.replace(destination)




def migrate_jobs(mapping: dict[str, str], apply: bool) -> int:
    changed = 0
    for path in sorted((ROOT / "research/acquisition-queue/jobs").glob("*.yml")):
        data = load_yaml(path)
        touched = False
        for artifact in data.get("artifacts") or []:
            if not isinstance(artifact, dict):
                continue
            old = str(artifact.get("path") or "")
            uri = mapping.get(old)
            if not uri:
                continue
            artifact.pop("path", None)
            artifact["uri"] = uri
            touched = True
        if touched:
            changed += 1
            if apply:
                path.write_text(dump_yaml(data), encoding="utf-8")
    return changed

def migrate_source_document(path: Path, mapping: dict[str, str], apply: bool) -> bool:
    data = load_yaml(path)
    source = data.get("source")
    if not isinstance(source, dict):
        return False
    old = str(source.get("path") or "")
    uri = mapping.get(old)
    if not uri:
        return False
    asset = {
        "uri": uri,
        "original_filename": source.get("original_filename") or Path(old).name,
        "media_type": source.get("media_type") or "application/octet-stream",
        "format": source.get("format"),
        "size_bytes": source.get("size_bytes"),
        "sha256": source.get("sha256"),
    }
    data.pop("source", None)
    data["asset"] = asset
    extraction = data.get("extraction")
    if isinstance(extraction, dict):
        extraction["source_paths"] = [mapping.get(str(item), item) for item in extraction.get("source_paths") or []]
    provenance = data.get("provenance")
    if isinstance(provenance, dict):
        notes = provenance.setdefault("notes", [])
        note = "Provider source bytes externalized to the BookWorksSources property-public-data workspace; Git retains provenance only."
        if isinstance(notes, list) and note not in notes:
            notes.append(note)
    if apply:
        path.write_text(dump_yaml(data), encoding="utf-8")
    return True


def replace_remaining_references(mapping: dict[str, str], apply: bool) -> int:
    changed = 0
    suffixes = {".yml", ".yaml", ".json", ".md", ".py", ".txt"}
    for path in tracked_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(ARCHIVE_PREFIX) or path.suffix.lower() not in suffixes or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        updated = text
        for old, uri in mapping.items():
            updated = updated.replace(old, uri)
        if updated != text:
            changed += 1
            if apply:
                path.write_text(updated, encoding="utf-8")
    return changed


def migrate(apply: bool) -> int:
    mapping = build_mapping()
    if not mapping:
        print("No legacy tracked acquisition artifact references remain.")
        return 0
    roots = load_asset_roots()
    workspace_root = roots.get(WORKSPACE)
    if workspace_root is None:
        print(
            "Missing asset_roots.property-public-data in .bookworks.local.yml; cannot externalize acquisition sources.",
            file=sys.stderr,
        )
        return 2

    bytes_total = 0
    missing: list[str] = []
    for old, uri in sorted(mapping.items()):
        source = ROOT / old
        if not source.is_file():
            missing.append(old)
            continue
        digest = sha256(source)
        bytes_total += source.stat().st_size
        verify_or_copy(source, destination_for(old, workspace_root), digest, apply)
    if missing:
        print("Migration cannot continue; referenced tracked artifacts are missing:", file=sys.stderr)
        for item in missing:
            print(f"  - {item}", file=sys.stderr)
        return 3

    jobs = migrate_jobs(mapping, apply)
    source_docs = 0
    for path in sorted((ROOT / "catalogs/source-documents").glob("*.yml")):
        if migrate_source_document(path, mapping, apply):
            source_docs += 1

    changed_refs = replace_remaining_references(mapping, apply)

    if apply:
        for old in sorted(mapping):
            (ROOT / old).unlink()
        # Empty provider/job directories are intentionally allowed to disappear.
        for directory in sorted((ROOT / "archive/acquisitions").glob("**/*"), reverse=True):
            if directory.is_dir():
                try:
                    directory.rmdir()
                except OSError:
                    pass

    mode = "Externalized" if apply else "Would externalize"
    print(f"{mode} {len(mapping)} acquisition artifact(s), {bytes_total / (1024 * 1024):.2f} MiB.")
    print(f"Acquisition jobs converted to asset URIs: {jobs}")
    print(f"Source-document records converted to asset URIs: {source_docs}")
    print(f"Other tracked text files with legacy path references: {changed_refs}")
    if not apply:
        print("Re-run with --apply to copy/checksum the bytes, rewrite provenance, and remove tracked payloads.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Perform the migration; default is read-only audit")
    args = parser.parse_args()
    return migrate(args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
