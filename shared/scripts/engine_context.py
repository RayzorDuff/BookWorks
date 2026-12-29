#!/usr/bin/env python3
"""Separate the BookWorks engine from the publication collection it operates on.

Engine resources (code, schemas, defaults, themes) resolve from the engine root.
Publications, catalogs, local configuration and outputs resolve from the
collection root. In the single-repository layout both are the same directory.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
from typing import Any

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
COLLECTION_ENV = "BOOKWORKS_COLLECTION_ROOT"
CONFIG_ENV = "BOOKWORKS_CONFIG"
MANIFEST_NAME = "bookworks.yml"
LOCAL_CONFIG_NAME = ".bookworks.local.yml"
COLLECTION_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class CollectionError(ValueError):
    pass


def engine_path(*parts: str) -> Path:
    return ENGINE_ROOT.joinpath(*parts)


def engine_version() -> str:
    path = engine_path("VERSION")
    return path.read_text(encoding="utf-8").strip() if path.is_file() else "unversioned"


def engine_commit() -> str:
    """HEAD of the engine checkout, or "" when it is not one."""
    if not engine_path(".git").exists():
        return ""
    done = subprocess.run(["git", "-C", str(ENGINE_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def _manifest_ancestor(start: Path) -> Path | None:
    for candidate in (start, *start.parents):
        if (candidate / MANIFEST_NAME).is_file():
            return candidate
    return None


def collection_root(book_dir: Path | str | None = None) -> Path:
    """Locate the collection: explicit setting, then manifest, then layout."""
    explicit = os.environ.get(COLLECTION_ENV)
    if explicit:
        root = Path(explicit).expanduser().resolve()
        if not root.is_dir():
            raise CollectionError(f"{COLLECTION_ENV} is not a directory: {root}")
        return root
    if book_dir is not None:
        # A relative book path that does not exist is reported by the caller.
        book = Path(book_dir).resolve()
        found = _manifest_ancestor(book)
        if found:
            return found
        if book.parent.name == "publications":
            return book.parent.parent
    return _manifest_ancestor(Path.cwd().resolve()) or Path.cwd().resolve()


def require_within(path: Path, *roots: Path) -> Path:
    """Reject paths that leave every allowed root by traversal or symlink."""
    resolved = path.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in roots):
        raise CollectionError(f"path escapes its collection: {path} -> {resolved}")
    return resolved


def load_manifest(root: Path) -> dict[str, Any]:
    """Return the collection manifest; an absent manifest is the legacy layout."""
    path = root / MANIFEST_NAME
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise CollectionError(f"{path} must contain a YAML mapping")
    identity = data.get("id")
    if not isinstance(identity, str) or not COLLECTION_ID_RE.fullmatch(identity):
        raise CollectionError(f"{path}: id must use lowercase letters, numbers, and hyphens")
    pin = data.get("engine") or {}
    if not isinstance(pin, dict):
        raise CollectionError(f"{path}: engine must be a mapping")
    wanted = pin.get("version")
    if wanted is not None and str(wanted) != engine_version():
        raise CollectionError(
            f"{path}: collection requires engine {wanted}, but this engine is {engine_version()}"
        )
    commit = pin.get("commit")
    if commit is not None and str(commit) != engine_commit():
        raise CollectionError(
            f"{path}: collection pins engine commit {commit}, but this engine is at {engine_commit() or 'no git commit'}"
        )
    return data


def canva_settings(root: Path | None = None) -> dict[str, str]:
    """Canva workspace and artwork manifests, configurable per collection."""
    manifest = load_manifest(root or collection_root())
    declared = manifest.get("canva_manifests") or {}
    settings = {name: str(declared.get(name, f"research/canva/{name.replace('_', '-')}.yml"))
                for name in ("designs", "chapter_art", "beverage_art", "page_art")}
    for value in settings.values():
        if Path(value).is_absolute() or ".." in Path(value).parts:
            raise CollectionError(f"canva_manifests paths must stay inside the collection: {value}")
    settings["workspace"] = str(manifest.get("canva_workspace") or "canva")
    return settings


def enter_collection(book_dir: Path | str | None = None) -> tuple[Path, str | None]:
    """Make the collection the working directory for this process and children.

    Returns the collection root and the book directory relative to it. A book
    path may be relative to the caller's directory or to the collection.
    """
    root = collection_root(book_dir)
    relative_book: str | None = None
    if book_dir is not None:
        given = Path(book_dir).expanduser()
        if given.is_absolute():
            book = given.resolve()
        elif os.environ.get(COLLECTION_ENV) and (root / given).is_dir():
            book = (root / given).resolve()
        else:
            book = given.resolve()
        if load_manifest(root) and book.is_dir():
            if not book.is_relative_to(root):
                raise CollectionError(f"publication {book} is outside collection {root}")
        relative_book = str(book.relative_to(root)) if book.is_relative_to(root) else str(book)
    else:
        load_manifest(root)
    if os.environ.get(COLLECTION_ENV):
        os.environ[COLLECTION_ENV] = str(root)
    os.chdir(root)
    return root, relative_book


def local_config_path(root: Path | None = None) -> Path:
    """Machine-local settings never fall back to another collection or the engine."""
    explicit = os.environ.get(CONFIG_ENV)
    if explicit:
        return Path(explicit).expanduser().resolve()
    return (root or collection_root()) / LOCAL_CONFIG_NAME


def collection_resource(root: Path, *candidates: str) -> Path | None:
    """Find a collection override first, then the engine default."""
    for base in (root, ENGINE_ROOT):
        for relative in candidates:
            path = base / relative
            if path.is_file():
                require_within(path, base)
                return path
    return None


def scoped_artifact_root(config: dict[str, Any], root: Path | None = None) -> str:
    """This collection's artifact root from machine-local settings, or "".

    `artifact_roots` maps collection ids to directories and never falls back to
    a broader root. Without it the single `artifact_root` applies.
    """
    scoped = config.get("artifact_roots")
    legacy = str(config.get("artifact_root") or "").strip()
    if scoped is None:
        return legacy
    if not isinstance(scoped, dict):
        raise CollectionError("artifact_roots must be a mapping of collection id to directory")
    identity = load_manifest(root or collection_root()).get("id")
    return str(scoped.get(identity) or "").strip() if identity else legacy


def registered_collections(config: Path) -> dict[str, Path]:
    """Read the opt-in machine-local `workspace.publication_roots` registry."""
    if not config.is_file():
        raise CollectionError(f"collection registry not found: {config}")
    data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    roots = (data.get("workspace") or {}).get("publication_roots") or {}
    if not isinstance(roots, dict) or not roots:
        raise CollectionError(f"{config}: workspace.publication_roots must be a non-empty mapping")
    result: dict[str, Path] = {}
    for name, raw in roots.items():
        if not COLLECTION_ID_RE.fullmatch(str(name)):
            raise CollectionError(f"{config}: invalid collection name {name!r}")
        root = Path(str(raw)).expanduser()
        root = (root if root.is_absolute() else config.parent / root).resolve()
        if not root.is_dir():
            raise CollectionError(f"{config}: collection {name!r} is not a directory: {root}")
        if root in result.values():
            raise CollectionError(f"{config}: collection root registered twice: {root}")
        identity = load_manifest(root).get("id")
        if identity != name:
            raise CollectionError(
                f"{config}: collection {name!r} does not match manifest id {identity!r} in {root}"
            )
        result[str(name)] = root
    return result
