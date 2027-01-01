#!/usr/bin/env python3
"""Keep the imagery a publication needs, so a fresh checkout builds complete.

Generated and external images are not tracked in Git. This finds the ones each
publication of this collection needs and:

  inventory    report every required asset, its class and where it can be had
  archive      copy locally available assets into the artifact archive
  materialize  restore missing assets into this checkout, verifying checksums
  verify       fail when a required asset is absent

The archive is the collection's artifact root. Assets are stored under
publication-assets/<slug>/, and the existing property-maps/<slug>/<version>/ and
research-maps/ layouts are read as they are. Extra read-only locations (for
example the pre-migration archive) come from --from or `artifact_fallback_roots`
in .bookworks.local.yml; separate several in one --from with ':'. Nothing is uploaded or deleted and no archived file is
overwritten. Files declared in external-assets.yml are refreshed from their
source workspaces exactly as a build does.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
from urllib.parse import unquote

import yaml

try:
    from engine_context import (CollectionError, canva_settings, enter_collection, local_config_path,
                                require_within, scoped_artifact_root)
    from materialize_publication_assets import materialize as materialize_external
except ModuleNotFoundError:
    from shared.scripts.materialize_publication_assets import materialize as materialize_external
    from shared.scripts.engine_context import (CollectionError, canva_settings, enter_collection,
                                               local_config_path, require_within, scoped_artifact_root)

from render_paths import RenderInputs

STORE = "publication-assets"
CANVA_CACHE = Path(".bookworks/canva")
IMAGE_REF = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)|<img[^>]+src=[\"']([^\"']+)", re.I)
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp", ".tif", ".tiff"}
REMOTE = re.compile(r"^(?:[a-z][a-z0-9+.-]+:|#)", re.I)


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data if isinstance(data, dict) else {}


def tracked_files(root: Path) -> set[str]:
    done = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True)
    return set(done.stdout.split("\0")) if done.returncode == 0 else set()


def within(root: Path, path: Path) -> str | None:
    """Collection-relative spelling of a path, or None when it leaves the collection."""
    normal = Path(os.path.normpath(path))
    return normal.as_posix() if not normal.is_absolute() and ".." not in normal.parts else None


def image_references(root: Path, book: Path, documents: list[Path]) -> set[str]:
    """Local images named by the documents, relative to the collection root."""
    found = set()
    for document in documents:
        if not (root / document).is_file():
            continue
        for first, second in IMAGE_REF.findall((root / document).read_text(encoding="utf-8", errors="replace")):
            value = unquote(first or second)
            if REMOTE.match(value):
                continue
            # Builds resolve against the publication, chapter and collection folders.
            candidates = [c for c in (within(root, document.parent / value), within(root, book / value),
                                      within(root, Path(value))) if c]
            existing = next((c for c in candidates if (root / c).is_file()), None)
            if existing:
                found.add(existing)
                continue
            # Absent: judge from the spelling which folder it was written against.
            if value.startswith(("publications/", "research/", "catalogs/", "composites/")):
                expected = within(root, Path(value))
            elif value.startswith(".."):
                expected = within(root, document.parent / value)
            else:
                expected = within(root, book / value)
            if expected:
                found.add(expected)
    return found


def publications(root: Path, only: str | None = None) -> list[Path]:
    if only:
        return [Path(only)]
    return sorted(p.parent.relative_to(root) for p in root.glob("publications/*/book.yml"))


def required_assets(root: Path, book: Path) -> dict[str, str]:
    """path -> class, for every image this publication expects to find on disk."""
    meta = load_yaml(root / book / "book.yml")
    documents = [p.relative_to(root) for p in sorted((root / book).rglob("*.md"))
                 if "output" not in p.relative_to(root / book).parts]
    wanted: dict[str, str] = {}
    for path in image_references(root, book, documents):
        if "/maps/parcel-context/" in path:
            wanted[path] = "parcel-map"
        elif path.startswith("research/") and "/maps/" in path:
            wanted[path] = "research-map"
        else:
            wanted[path] = "publication-image"
    for item in load_yaml(root / book / "external-assets.yml").get("assets") or []:
        path = within(root, book / str(item.get("destination") or ""))
        if path:
            wanted[path] = "external-source"
    if meta.get("cover_image"):
        path = within(root, book / str(meta["cover_image"]))
        if path:
            wanted.setdefault(path, "publication-image")
    return wanted


def canva_folders(root: Path, book: Path) -> list[str]:
    """Optional decorative artwork, relative to the Canva source workspace."""
    meta = load_yaml(root / book / "book.yml")
    slug = str(meta.get("slug") or book.name)
    theme = str((meta.get("presentation") or {}).get("theme") or "")
    folders = [f"canva/chapter-art/{slug}"]
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", theme):
        folders.append(f"canva/styles/{theme}")
    return folders


class Archive:
    """The writable artifact root followed by read-only fallbacks."""

    def __init__(self, root: Path, explicit: str | None = None, extra: list[str] | None = None,
                 canva_root: str | None = None):
        config = load_yaml(local_config_path(root))
        primary = explicit or scoped_artifact_root(config, root)
        fallbacks = [*(extra or []), *(config.get("artifact_fallback_roots") or [])]
        self.primary = Path(primary).expanduser() if primary else None
        self.roots = [p for p in [self.primary, *(Path(str(f)).expanduser() for f in fallbacks)] if p]
        workspace = (config.get("asset_roots") or {}).get(canva_settings(root)["workspace"])
        workspace = canva_root or workspace
        self.canva = Path(str(workspace)).expanduser() if workspace else root / CANVA_CACHE

    def locate(self, root: Path, book: Path, path: str, kind: str) -> tuple[Path, str] | None:
        """(source file, expected sha256 or "") for one missing asset."""
        meta = load_yaml(root / book / "book.yml")
        slug = str(meta.get("slug") or book.name)
        for base in self.roots:
            stored = base / STORE / slug / path
            if stored.is_file():
                require_within(stored, base)
                expected = load_yaml(base / STORE / slug / "manifest.yml").get("files", {}).get(path, "")
                return stored, expected
            if kind == "research-map":
                legacy = base / "research-maps" / Path(path).relative_to("research")
                if legacy.is_file():
                    require_within(legacy, base)
                    return legacy, ""
            if kind == "parcel-map":
                found = parcel_map(base / "property-maps" / slug, str(meta.get("version") or "unversioned"),
                                   Path(path).name)
                if found:
                    require_within(found[0], base)
                    return found
        return None


def version_key(name: str) -> tuple:
    return tuple(int(p) if p.isdigit() else 0 for p in re.split(r"[.-]", name))


def parcel_map(folder: Path, version: str, name: str) -> tuple[Path, str] | None:
    """This edition's archived map, otherwise the newest earlier archived one."""
    if not folder.is_dir():
        return None
    versions = sorted((p for p in folder.iterdir() if p.is_dir()), key=lambda p: version_key(p.name))
    ordered = [p for p in versions if p.name == version]
    ordered += [p for p in reversed(versions) if version_key(p.name) < version_key(version)]
    for directory in ordered:
        source = directory / name
        if not source.is_file():
            continue
        manifest = load_yaml(directory / "parcel-context-map-manifest.yml")
        rows = [*(manifest.get("maps") or []), manifest.get("overview") or {}]
        expected = next((str(r.get("png_sha256")) for r in rows
                         if r.get("png") and Path(str(r["png"])).name == name), "")
        return source, expected
    return None


def survey(root: Path, archive: Archive, only: str | None = None) -> list[dict[str, str]]:
    tracked = tracked_files(root)
    workspaces = RenderInputs(root, Path(only or ".")).roots
    rows = []
    for book in publications(root, only):
        for path, kind in sorted(required_assets(root, book).items()):
            present = (root / path).is_file()
            try:
                require_within(root / path, root, *workspaces)
            except CollectionError:
                rows.append({"publication": book.name, "path": path, "class": kind, "status": "unsafe"})
                continue
            row = {"publication": book.name, "path": path, "class": kind,
                   "status": "tracked" if path in tracked else "present" if present else "missing"}
            if not present:
                try:
                    found = archive.locate(root, book, path, kind)
                except CollectionError:
                    found = None
                if found:
                    row["status"], row["source"] = "archived", str(found[0])
            rows.append(row)
    return rows


def copy_new(source: Path, destination: Path, boundary: Path) -> str:
    """Copy unless present. The destination, symlinks resolved, must stay inside boundary."""
    require_within(destination, boundary)
    if destination.exists():
        return "unchanged" if digest(destination) == digest(source) else "conflict"
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return "copied"


def archive_book(root: Path, archive: Archive, book: Path, tracked: set[str],
                 counts: dict[str, int], failed: list[str]) -> None:
    require_within(root / book, root)
    slug = str(load_yaml(root / book / "book.yml").get("slug") or book.name)
    store = archive.primary / STORE / slug
    manifest = store / "manifest.yml"
    require_within(manifest, archive.primary)
    files = load_yaml(manifest).get("files", {})
    # Referenced images, plus artwork a build picks up by folder.
    local = {p.relative_to(root).as_posix() for p in (root / book / "assets").rglob("*")
             if p.suffix.lower() in IMAGE_SUFFIXES}
    items = [(root / path, path, root) for path in sorted(local | set(required_assets(root, book)))
             if path not in tracked and (root / path).is_file()]
    for folder in canva_folders(root, book):
        items += [(p, f"_canva/{p.relative_to(archive.canva).as_posix()}", archive.canva)
                  for p in sorted((archive.canva / folder).glob("*")) if p.is_file()]
    for source, name, origin in items:
        try:
            # A link out of its own folder would pull unrelated files into the archive.
            require_within(source, origin)
            result = copy_new(source, store / name, archive.primary)
        except CollectionError as error:
            failed.append(str(error))
            continue
        counts[result] += 1
        if result == "conflict":
            print(f"CONFLICT: {store / name} differs from {source}; the archived copy was kept", file=sys.stderr)
        else:
            files[name] = digest(store / name)
    if items and store.is_dir():
        manifest.write_text(yaml.safe_dump({"files": dict(sorted(files.items()))}), encoding="utf-8")


def archive_assets(root: Path, archive: Archive, only: str | None = None) -> int:
    if not archive.primary:
        raise ValueError("Configure artifact_roots for this collection, or pass --archive-root")
    tracked = tracked_files(root)
    counts = {"copied": 0, "unchanged": 0, "conflict": 0}
    failed: list[str] = []
    for book in publications(root, only):
        try:
            archive_book(root, archive, book, tracked, counts, failed)
        except CollectionError as error:
            failed.append(str(error))
    for problem in failed:
        print(f"REJECTED: {problem}", file=sys.stderr)
    print(f"Archive: {counts['copied']} copied, {counts['unchanged']} unchanged, "
          f"{counts['conflict']} conflicts, {len(failed)} rejected.")
    return 1 if counts["conflict"] or failed else 0


def materialize_assets(root: Path, archive: Archive, only: str | None = None) -> int:
    restored, failed = 0, []
    for book in publications(root, only):
        try:
            require_within(root / book, root)
        except CollectionError as error:
            failed.append(str(error))
            continue
        # Declared external sources come from their source workspaces, as in a build.
        try:
            restored += len(materialize_external(root / book, config_path=local_config_path(root)))
        except (OSError, ValueError) as error:
            failed.append(f"{book}/external-assets.yml: {error}")
        for path, kind in sorted(required_assets(root, book).items()):
            try:
                require_within(root / path, root)
                if (root / path).is_file():
                    continue
                found = archive.locate(root, book, path, kind)
            except CollectionError as error:
                failed.append(str(error))
                continue
            if not found:
                if kind != "external-source":  # already reported above
                    failed.append(f"{path}: not in any archive location")
                continue
            source, expected = found
            if expected and digest(source) != expected:
                failed.append(f"{path}: archived copy fails its checksum: {source}")
                continue
            try:
                copy_new(source, root / path, root)
            except CollectionError as error:
                failed.append(str(error))
                continue
            restored += 1
        slug = str(load_yaml(root / book / "book.yml").get("slug") or book.name)
        for base in archive.roots:
            store = base / STORE / slug
            for name, expected in load_yaml(store / "manifest.yml").get("files", {}).items():
                if ".." in Path(name).parts or Path(name).is_absolute():
                    continue
                if name.startswith("_canva/canva/"):
                    # Restore art only into the local cache, never into a source workspace.
                    if archive.canva != root / CANVA_CACHE:
                        continue
                    destination = archive.canva / name.removeprefix("_canva/")
                else:
                    destination = root / name
                try:
                    require_within(destination, root)
                    require_within(store / name, base)
                except CollectionError as error:
                    failed.append(str(error))
                    continue
                if destination.exists():
                    continue
                if not (store / name).is_file() or digest(store / name) != expected:
                    failed.append(f"{name}: archived copy missing or changed under {store}")
                    continue
                copy_new(store / name, destination, root)
                restored += 1
    for problem in failed:
        print(f"MISSING: {problem}", file=sys.stderr)
    print(f"Materialized {restored} file(s); {len(failed)} unresolved.")
    return 2 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["inventory", "archive", "materialize", "verify"])
    parser.add_argument("--book", help="one publication directory")
    parser.add_argument("--archive-root", help="override this collection's artifact root")
    parser.add_argument("--from", dest="fallbacks", action="append", default=[],
                        help="additional read-only archive locations, ':'-separated; repeatable")
    parser.add_argument("--canva-root", help="Canva workspace to archive art from, when no manifest names one")
    args = parser.parse_args()
    root, book = enter_collection(args.book)
    fallbacks = [p for value in args.fallbacks for p in value.split(os.pathsep) if p]
    archive = Archive(root, args.archive_root, fallbacks, args.canva_root)
    if args.command == "archive":
        return archive_assets(root, archive, book)
    if args.command == "materialize":
        return materialize_assets(root, archive, book)
    rows = survey(root, archive, book)
    if args.command == "inventory":
        print(yaml.safe_dump({"assets": rows}, sort_keys=False), end="")
        return 0
    unsafe = [r for r in rows if r["status"] == "unsafe"]
    for row in unsafe:
        print(f"UNSAFE: {row['path']} ({row['class']}) resolves outside the collection", file=sys.stderr)
    missing = unsafe + [r for r in rows if r["status"] in ("missing", "archived")]
    for row in missing[len(unsafe):]:
        print(f"MISSING: {row['path']} ({row['class']}"
              + (", available: run assets-materialize)" if row["status"] == "archived" else ")"), file=sys.stderr)
    print(f"Verified {len(rows) - len(missing)} of {len(rows)} required asset(s).")
    return 2 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
