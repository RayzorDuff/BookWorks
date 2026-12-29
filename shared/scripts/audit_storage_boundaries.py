#!/usr/bin/env python3
"""Audit BookWorks source/artifact storage boundaries and Git reachability."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

import yaml

try:
    from engine_context import collection_root, local_config_path, scoped_artifact_root
except ModuleNotFoundError:
    from shared.scripts.engine_context import collection_root, local_config_path, scoped_artifact_root

ROOT = collection_root()
ALLOWED_ACQUISITION_TRACKED = {
    "archive/acquisitions/.gitkeep",
    "archive/acquisitions/README.md",
}


def git_lines(*args: str) -> list[str]:
    proc = subprocess.run(["git", *args], cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True)
    return [line for line in proc.stdout.splitlines() if line.strip()]


def tracked_boundary_violations() -> list[str]:
    tracked = git_lines("ls-files")
    problems: list[str] = []
    for rel in tracked:
        path = ROOT / rel
        if rel.startswith("archive/acquisitions/") and rel not in ALLOWED_ACQUISITION_TRACKED and path.exists():
            problems.append(f"tracked acquisition source payload: {rel}")
        if rel.startswith("publications/") and "/assets/" in rel:
            suffix = Path(rel).suffix.lower()
            if suffix in {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".zip", ".eml"} and path.exists():
                problems.append(f"tracked publication source/artifact payload: {rel}")
        if rel.startswith("research/") and "/maps/" in rel and Path(rel).suffix.lower() in {".png", ".svg"} and path.exists():
            problems.append(f"tracked generated research-map artifact: {rel}")
        if rel.startswith("publications/") and "/output/" in rel and not rel.endswith("/.gitkeep"):
            problems.append(f"tracked publication output artifact: {rel}")
    return problems


def local_workspace_observations() -> list[str]:
    config = local_config_path(ROOT)
    if not config.exists():
        return ["local configuration unavailable; storage destination names were not verified"]
    data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    observations: list[str] = []
    artifact_root = scoped_artifact_root(data, ROOT)
    source_root = str(((data.get("asset_roots") or {}).get("property-public-data")) or "")
    if "BookWorksArtifacts" not in artifact_root:
        observations.append(f"artifact_root does not identify BookWorksArtifacts: {artifact_root or '<missing>'}")
    if "BookWorksSources" not in source_root:
        observations.append(f"property-public-data root does not identify BookWorksSources: {source_root or '<missing>'}")
    return observations


def history_large_objects(threshold_mib: float) -> list[tuple[float, str, str]]:
    threshold = int(threshold_mib * 1024 * 1024)
    objects: list[tuple[float, str, str]] = []
    for line in git_lines("rev-list", "--objects", "--all"):
        oid, _, name = line.partition(" ")
        if not name:
            continue
        proc = subprocess.run(
            ["git", "cat-file", "-s", oid], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        )
        if proc.returncode:
            continue
        try:
            size = int(proc.stdout.strip())
        except ValueError:
            continue
        if size >= threshold:
            objects.append((size / (1024 * 1024), oid, name))
    objects.sort(reverse=True)
    return objects


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true", help="also report large objects reachable from any Git ref")
    parser.add_argument("--history-threshold-mib", type=float, default=10.0)
    args = parser.parse_args()

    problems = tracked_boundary_violations()
    observations = local_workspace_observations()
    if problems:
        print("Storage-boundary audit failed:", file=sys.stderr)
        for item in problems:
            print(f"  - {item}", file=sys.stderr)
    else:
        print("Storage-boundary audit passed: source payloads and generated artifacts are not tracked by Git.")
    for item in observations:
        print(f"Storage configuration warning: {item}", file=sys.stderr)

    if args.history:
        large = history_large_objects(args.history_threshold_mib)
        if large:
            print(f"Large Git-history objects >= {args.history_threshold_mib:g} MiB:")
            for size, oid, name in large:
                print(f"  {size:8.2f} MiB  {oid[:12]}  {name}")
        else:
            print(f"No Git-history objects >= {args.history_threshold_mib:g} MiB.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
