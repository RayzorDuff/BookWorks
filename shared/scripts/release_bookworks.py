#!/usr/bin/env python3
"""Prepare a BookWorks framework release without committing, tagging, or publishing it."""
from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import re
import subprocess
import sys
from typing import Iterable

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$")


def run(command: Iterable[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command),
        cwd=ROOT,
        check=check,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def ensure_git_repository() -> None:
    result = run(["git", "rev-parse", "--show-toplevel"], check=False)
    if result.returncode != 0:
        raise SystemExit("release-bookworks must run inside a Git working tree.")
    if pathlib.Path(result.stdout.strip()).resolve() != ROOT:
        raise SystemExit(f"Git root does not match BookWorks root: {result.stdout.strip()}")


def ensure_clean_tree(allow_dirty: bool) -> None:
    status = run(["git", "status", "--porcelain"], check=False)
    if status.returncode != 0:
        raise SystemExit(status.stdout.strip() or "Unable to inspect Git working tree.")
    if status.stdout.strip() and not allow_dirty:
        raise SystemExit(
            "Working tree is not clean. Commit or stash changes first, "
            "or rerun with ALLOW_DIRTY=1 after reviewing the risk."
        )


def load_version_metadata(path: pathlib.Path) -> dict:
    if not path.exists():
        raise SystemExit(f"Missing required version metadata: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SystemExit(f"Expected a YAML mapping in {path}")
    framework = data.get("framework")
    if not isinstance(framework, dict):
        raise SystemExit(f"Expected framework mapping in {path}")
    return data


def update_readme(text: str, version: str) -> str:
    pattern = re.compile(r"^(Current framework version:\s*\*\*)([^*]+)(\*\*\.)$", re.MULTILINE)
    updated, count = pattern.subn(rf"\g<1>{version}\g<3>", text, count=1)
    if count != 1:
        raise SystemExit("Could not locate the current framework version line in README.md")
    return updated


def write_release_files(version: str, release_date: str, status: str | None) -> dict[pathlib.Path, bytes | None]:
    version_path = ROOT / "VERSION"
    metadata_path = ROOT / "VERSION.yml"
    readme_path = ROOT / "README.md"
    paths = (version_path, metadata_path, readme_path)
    backups = {path: path.read_bytes() if path.exists() else None for path in paths}

    metadata = load_version_metadata(metadata_path)
    framework = metadata["framework"]
    framework["version"] = version
    framework["release_date"] = release_date
    if status:
        framework["status"] = status

    version_path.write_text(version + "\n", encoding="utf-8")
    metadata_path.write_text(
        yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    readme_path.write_text(
        update_readme(readme_path.read_text(encoding="utf-8"), version),
        encoding="utf-8",
    )
    return backups


def restore(backups: dict[pathlib.Path, bytes | None]) -> None:
    for path, content in backups.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(content)


def standalone_engine() -> bool:
    """The engine repository carries its overlay Makefile and no publications."""
    return not (ROOT / "publications").is_dir()


def check_targets() -> tuple[str, str]:
    return ("test", "examples") if standalone_engine() else ("validate", "build")


def run_checks(skip_checks: bool) -> None:
    if skip_checks:
        print("Skipping validation/build checks by request.")
        return
    for target in check_targets():
        print(f"Running make {target} ...")
        result = run(["make", target], check=False)
        if result.stdout:
            print(result.stdout, end="" if result.stdout.endswith("\n") else "\n")
        if result.returncode != 0:
            raise RuntimeError(f"make {target} failed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="Semantic version, for example 3.1.0")
    parser.add_argument("--release-date", default=dt.date.today().isoformat())
    parser.add_argument("--status", help="Optional framework status written to VERSION.yml")
    parser.add_argument("--allow-dirty", action="store_true")
    parser.add_argument("--skip-checks", action="store_true")
    args = parser.parse_args()

    if not SEMVER_RE.fullmatch(args.version):
        raise SystemExit(f"Invalid semantic version: {args.version}")
    try:
        dt.date.fromisoformat(args.release_date)
    except ValueError as exc:
        raise SystemExit(f"Invalid release date {args.release_date!r}; expected YYYY-MM-DD") from exc

    ensure_git_repository()
    ensure_clean_tree(args.allow_dirty)
    current = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if current == args.version:
        raise SystemExit(f"BookWorks is already at version {args.version}")

    backups = write_release_files(args.version, args.release_date, args.status)
    try:
        run_checks(args.skip_checks)
    except Exception as exc:
        restore(backups)
        print(f"Release preparation failed; restored version files: {exc}", file=sys.stderr)
        return 1

    tag = f"v{args.version}" if standalone_engine() else f"bookworks-v{args.version}"
    print("\nBookWorks release preparation complete.")
    print(f"  Previous version: {current}")
    print(f"  Prepared version: {args.version}")
    print(f"  Release date:     {args.release_date}")
    print("\nReview and complete the release with:")
    print("  git diff -- VERSION VERSION.yml README.md")
    print("  # Update CHANGELOG.md and releases/bookworks/v%s/RELEASE_NOTES.md" % args.version)
    print("  git add VERSION VERSION.yml README.md CHANGELOG.md releases/")
    print(f'  git commit -m "chore(bookworks): prepare v{args.version} release"')
    print(f'  git tag -a {tag} -m "BookWorks v{args.version}"')
    print("  git push origin main")
    print(f"  git push origin {tag}")
    print("\nThis command does not commit, tag, push, or publish a GitHub release.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
