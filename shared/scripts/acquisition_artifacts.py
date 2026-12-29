#!/usr/bin/env python3
"""Resolve acquisition-job artifact references from legacy repo paths or external workspaces."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

try:
    from shared.scripts.asset_workspaces import load_asset_roots, resolve_asset_uri
except ImportError:
    from scripts.asset_workspaces import load_asset_roots, resolve_asset_uri  # type: ignore

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()


def resolve_acquisition_artifact(
    artifact: dict[str, Any],
    *,
    roots: dict[str, Path] | None = None,
    repository_root: Path = ROOT,
) -> Path:
    """Resolve one artifact entry while retaining backward compatibility for old jobs."""
    if not isinstance(artifact, dict):
        raise ValueError("acquisition artifact must be a mapping")
    uri = str(artifact.get("uri") or "").strip()
    path = str(artifact.get("path") or "").strip()
    if bool(uri) == bool(path):
        raise ValueError("acquisition artifact must contain exactly one of uri or path")
    if uri:
        resolved = resolve_asset_uri(uri, roots if roots is not None else load_asset_roots())
        if resolved is None:
            raise ValueError(f"No local asset root is configured for acquisition artifact {uri}")
        return resolved
    candidate = (repository_root / path).resolve(strict=False)
    repo = repository_root.resolve(strict=False)
    try:
        candidate.relative_to(repo)
    except ValueError as exc:
        raise ValueError(f"Acquisition artifact path escapes repository: {path}") from exc
    return candidate
