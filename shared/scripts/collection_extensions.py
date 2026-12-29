#!/usr/bin/env python3
"""Load collection-owned extensions from <collection>/shared/extensions/*.py.

A module may define:
  RENDERERS = {name: {"render": fn(records, config, repo_root) -> str,
                      "requires": ("catalog",), "records": True}}
  CATALOG_VALIDATORS = {catalog_dir_name: fn(path, data, publication_ids) -> [str]}
  RELEASE_ATTACHMENTS = {name: fn(root, revision) -> {"documents": [...], ...}}

Extensions execute during validation and builds: use only trusted collections.
"""
from __future__ import annotations

import importlib.util
from functools import lru_cache
from pathlib import Path
from typing import Any

try:
    from engine_context import require_within
except ModuleNotFoundError:
    from shared.scripts.engine_context import require_within


@lru_cache(maxsize=None)
def _load_all(root: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    attachments: dict[str, Any] = {}
    renderers: dict[str, Any] = {}
    validators: dict[str, Any] = {}
    directory = Path(root) / "shared" / "extensions"
    for path in sorted(directory.glob("*.py")):
        require_within(path, Path(root))
        spec = importlib.util.spec_from_file_location(f"bookworks_ext_{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for target, attribute in ((renderers, "RENDERERS"), (validators, "CATALOG_VALIDATORS"),
                                  (attachments, "RELEASE_ATTACHMENTS")):
            for name, value in getattr(module, attribute, {}).items():
                if name in target:
                    raise ValueError(f"{path}: extension {name!r} is already registered")
                target[name] = value
    return renderers, validators, attachments


def load(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    return _load_all(root)[:2]


def release_attachments(root: Path) -> dict[str, Any]:
    return _load_all(root)[2]
