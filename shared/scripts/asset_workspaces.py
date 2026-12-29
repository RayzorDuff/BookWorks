#!/usr/bin/env python3
"""Resolve portable BookWorks asset URIs through optional local workspace roots."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
from typing import Any
from urllib.parse import urlsplit

import yaml

try:
    from engine_context import local_config_path
except ModuleNotFoundError:
    from shared.scripts.engine_context import local_config_path

# Resolved once for command-line defaults; loading re-resolves per collection.
DEFAULT_CONFIG = local_config_path()
WORKSPACE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class UniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader: UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"duplicate configuration key: {key}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping,
)


@dataclass(frozen=True)
class AssetReference:
    uri: str
    workspace: str
    relative_path: PurePosixPath


class WorkspaceConfigError(ValueError):
    pass


class AssetURIError(ValueError):
    pass


def load_asset_roots(config_path: Path | None = None) -> dict[str, Path]:
    path = config_path or local_config_path()
    if not path.exists():
        return {}
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader) or {}
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise WorkspaceConfigError(f"Unable to load {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise WorkspaceConfigError(f"{path} must contain a YAML mapping")
    roots = data.get("asset_roots", {})
    if not isinstance(roots, dict):
        raise WorkspaceConfigError(f"{path}: asset_roots must be a mapping")
    result: dict[str, Path] = {}
    for name, raw_path in roots.items():
        if not isinstance(name, str) or not WORKSPACE_RE.fullmatch(name):
            raise WorkspaceConfigError(
                f"{path}: invalid workspace name {name!r}; use lowercase letters, numbers, and hyphens"
            )
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise WorkspaceConfigError(f"{path}: asset root for {name!r} must be a non-empty path")
        root = Path(raw_path).expanduser()
        if not root.is_absolute():
            raise WorkspaceConfigError(f"{path}: asset root for {name!r} must be absolute")
        result[name] = root.resolve(strict=False)
    return result


def parse_asset_uri(uri: str) -> AssetReference:
    if not isinstance(uri, str) or not uri.startswith("bwasset://"):
        raise AssetURIError("asset URI must use bwasset://<workspace>/<relative-path>")
    parts = urlsplit(uri)
    if parts.scheme != "bwasset" or not parts.netloc:
        raise AssetURIError("asset URI must include a workspace name")
    workspace = parts.netloc
    if not WORKSPACE_RE.fullmatch(workspace):
        raise AssetURIError(f"invalid workspace name in asset URI: {workspace!r}")
    if parts.query or parts.fragment:
        raise AssetURIError("asset URI must not contain a query string or fragment")
    raw_path = parts.path.lstrip("/")
    if not raw_path:
        raise AssetURIError("asset URI must include a relative path")
    if "\\" in raw_path:
        raise AssetURIError("asset URI paths must use forward slashes")
    raw_segments = raw_path.split("/")
    if any(segment in {"", ".", ".."} for segment in raw_segments):
        raise AssetURIError("asset URI path must be normalized and may not contain . or .. segments")
    relative = PurePosixPath(raw_path)
    if relative.is_absolute():
        raise AssetURIError("asset URI path must be relative")
    if relative.parts and re.fullmatch(r"[A-Za-z]:", relative.parts[0]):
        raise AssetURIError("asset URI must not contain a Windows absolute path")
    return AssetReference(uri=uri, workspace=workspace, relative_path=relative)


def resolve_asset_uri(uri: str, roots: dict[str, Path]) -> Path | None:
    reference = parse_asset_uri(uri)
    root = roots.get(reference.workspace)
    if root is None:
        return None
    # Canonicalize both the configured root and candidate before containment
    # checks. macOS exposes temporary directories through /var while pathlib
    # may resolve the same location through /private/var; symlinked workspace
    # roots have the same issue on other platforms.
    resolved_root = root.expanduser().resolve(strict=False)
    candidate = resolved_root.joinpath(*reference.relative_path.parts).resolve(strict=False)
    try:
        candidate.relative_to(resolved_root)
    except ValueError as exc:
        raise AssetURIError("asset URI resolves outside its configured workspace") from exc
    return candidate


def asset_uri(workspace: str, relative_path: str) -> str:
    return parse_asset_uri(f"bwasset://{workspace}/{relative_path}").uri
