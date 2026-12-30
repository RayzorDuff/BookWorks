#!/usr/bin/env python3
"""Resolve portable BookWorks asset URIs through optional local workspace roots."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any
import unicodedata
from urllib.parse import urlsplit

import yaml

try:
    from engine_context import local_config_path
except ModuleNotFoundError:
    from shared.scripts.engine_context import local_config_path

# Resolved once for command-line defaults; loading re-resolves per collection.
DEFAULT_CONFIG = local_config_path()
WORKSPACE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
CONTENT_ADDRESSED_NAME_RE = re.compile(r"^([0-9a-f]{64})(?:\.([A-Za-z0-9]{1,16}))?$")
SAFE_EXTENSION_RE = re.compile(r"^\.[a-z0-9]{1,16}$")

# Deterministic extensions for common attachment media types so new filenames
# do not depend on platform-specific mimetypes registries.
MIME_EXTENSION_MAP: dict[str, str] = {
    "application/pdf": ".pdf",
    "application/json": ".json",
    "application/xml": ".xml",
    "application/zip": ".zip",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/tiff": ".tif",
    "image/svg+xml": ".svg",
    "message/rfc822": ".eml",
    "text/plain": ".txt",
    "text/csv": ".csv",
    "text/html": ".html",
    "text/xml": ".xml",
    "text/calendar": ".ics",
}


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


class AssetResolutionError(AssetURIError):
    """Structured error raised when verified asset resolution fails closed."""

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        uri: str,
        candidates: tuple[Path, ...] = (),
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.uri = uri
        self.candidates = candidates


@dataclass(frozen=True)
class ResolvedAsset:
    """Verified on-disk asset resolved within one configured workspace."""

    uri: str
    workspace: str
    requested_path: Path
    resolved_path: Path
    match_kind: str  # "exact", "unicode_equivalent", or "extension_variant"
    sha256: str
    size_bytes: int
    expected_sha256: str | None = None
    sibling_variants: tuple[Path, ...] = ()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_sha256(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if not SHA256_RE.fullmatch(normalized):
        raise ValueError(f"invalid SHA-256 digest: {value!r}")
    return normalized


def parse_content_addressed_name(filename: str) -> tuple[str, str] | None:
    """Return ``(sha256, extension)`` if ``filename`` is SHA-256-addressed."""
    canonical = unicodedata.normalize("NFC", filename)
    match = CONTENT_ADDRESSED_NAME_RE.fullmatch(canonical)
    if not match:
        return None
    digest = match.group(1)
    ext = f".{match.group(2).lower()}" if match.group(2) else ""
    return digest, ext


def preferred_extension_for_media_type(
    media_type: str | None,
    *,
    original_filename: str | None = None,
    default: str = ".blob",
) -> str:
    """Return a deterministic lowercase extension for a new content-addressed attachment."""
    normalized_mime = (media_type or "").split(";", 1)[0].strip().lower()
    if normalized_mime in MIME_EXTENSION_MAP:
        return MIME_EXTENSION_MAP[normalized_mime]

    if normalized_mime and normalized_mime != "application/octet-stream":
        guessed = mimetypes.guess_extension(normalized_mime)
        if guessed:
            ext = guessed.lower()
            if ext == ".jpe":
                ext = ".jpg"
            if SAFE_EXTENSION_RE.fullmatch(ext):
                return ext

    if original_filename:
        suffix = PurePosixPath(original_filename.replace("\\", "/")).suffix.lower()
        if SAFE_EXTENSION_RE.fullmatch(suffix):
            return suffix

    if not SAFE_EXTENSION_RE.fullmatch(default.lower()):
        return ".blob"
    return default.lower()


def content_addressed_filename(
    sha256: str,
    *,
    media_type: str | None = None,
    original_filename: str | None = None,
    default_extension: str = ".blob",
) -> str:
    """Format a new content-addressed attachment filename using SHA-256 + MIME extension."""
    digest = normalize_sha256(sha256)
    assert digest is not None
    ext = preferred_extension_for_media_type(
        media_type,
        original_filename=original_filename,
        default=default_extension,
    )
    return f"{digest}{ext}"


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


def _ensure_within_workspace(candidate: Path, resolved_root: Path, uri: str) -> Path:
    """Resolve symlinks and verify ``candidate`` stays inside ``resolved_root``."""
    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise AssetResolutionError(
            f"asset URI resolves outside its configured workspace: {uri}",
            reason="unsafe_path",
            uri=uri,
            candidates=(candidate,),
        ) from exc
    return resolved


def _find_sibling_variants(
    resolved_path: Path,
    *,
    expected_sha256: str | None = None,
) -> tuple[Path, ...]:
    """Return non-identical sibling variants (Unicode or content-addressed extension) in the same directory."""
    parent = resolved_path.parent
    if not parent.is_dir():
        return ()
    target_name = resolved_path.name
    target_nfc = unicodedata.normalize("NFC", target_name)
    parsed_target = parse_content_addressed_name(target_name)
    target_digest = expected_sha256 or (parsed_target[0] if parsed_target else None)

    siblings: list[Path] = []
    for entry in sorted(parent.iterdir(), key=lambda p: p.name):
        if entry.name == target_name or entry.name.startswith("."):
            continue
        if unicodedata.normalize("NFC", entry.name) == target_nfc:
            siblings.append(entry)
            continue
        if target_digest is not None:
            parsed_entry = parse_content_addressed_name(entry.name)
            if parsed_entry is not None and parsed_entry[0] == target_digest:
                siblings.append(entry)
    return tuple(siblings)


def _verify_file_candidate(
    *,
    uri: str,
    workspace: str,
    requested_path: Path,
    candidate: Path,
    resolved_root: Path,
    match_kind: str,
    expected_sha256: str | None,
    expected_size_bytes: int | None,
    enforce_filename_digest: bool,
) -> ResolvedAsset:
    resolved = _ensure_within_workspace(candidate, resolved_root, uri)
    if not resolved.exists():
        raise AssetResolutionError(
            f"external asset target does not exist: {uri}",
            reason="missing",
            uri=uri,
            candidates=(candidate,),
        )
    if not resolved.is_file():
        raise AssetResolutionError(
            f"external asset is not a file: {uri}",
            reason="not_a_file",
            uri=uri,
            candidates=(resolved,),
        )

    parsed_requested = parse_content_addressed_name(requested_path.name)
    parsed_resolved = parse_content_addressed_name(resolved.name)
    filename_digest = (
        parsed_requested[0]
        if parsed_requested is not None
        else (parsed_resolved[0] if parsed_resolved is not None else None)
    )
    if (
        expected_sha256 is not None
        and filename_digest is not None
        and expected_sha256 != filename_digest
    ):
        raise AssetResolutionError(
            f"declared SHA-256 {expected_sha256} does not match content-addressed filename "
            f"digest {filename_digest} for {uri}",
            reason="hash_mismatch",
            uri=uri,
            candidates=(resolved,),
        )

    authoritative_sha256 = expected_sha256 or (
        filename_digest if enforce_filename_digest else None
    )
    actual_sha256 = sha256_file(resolved)
    actual_size = resolved.stat().st_size

    if authoritative_sha256 is not None and actual_sha256 != authoritative_sha256:
        raise AssetResolutionError(
            f"SHA-256 mismatch for {uri} ({resolved.name}): "
            f"expected {authoritative_sha256}, got {actual_sha256}",
            reason="hash_mismatch",
            uri=uri,
            candidates=(resolved,),
        )
    if expected_size_bytes is not None and actual_size != expected_size_bytes:
        raise AssetResolutionError(
            f"size_bytes mismatch for {uri} ({resolved.name}): "
            f"expected {expected_size_bytes}, got {actual_size}",
            reason="size_mismatch",
            uri=uri,
            candidates=(resolved,),
        )

    siblings = _find_sibling_variants(
        resolved,
        expected_sha256=authoritative_sha256 if (parsed_requested or parsed_resolved) else None,
    )
    return ResolvedAsset(
        uri=uri,
        workspace=workspace,
        requested_path=requested_path,
        resolved_path=resolved,
        match_kind=match_kind,
        sha256=actual_sha256,
        size_bytes=actual_size,
        expected_sha256=authoritative_sha256,
        sibling_variants=siblings,
    )


def resolve_verified_asset(
    uri: str,
    roots: dict[str, Path],
    *,
    expected_sha256: str | None = None,
    expected_size_bytes: int | None = None,
    require_configured: bool = False,
) -> ResolvedAsset | None:
    """Resolve and verify an external asset URI within its configured workspace only.

    Resolution order within the named workspace (never falling back to other
    workspaces and never modifying files or manifests):
      1. Exact path match.
      2. Canonical Unicode equivalent (NFC/NFD) across directory and filename segments.
      3. Content-addressed SHA-256 extension variant (e.g. ``<sha256>`` <->
         ``<sha256>.pdf`` <-> ``<sha256>.blob``) in the same parent directory.

    Rejects unsafe paths (traversal or symlink escape), ambiguous candidates,
    non-file targets, and content hash or size mismatches.
    """
    reference = parse_asset_uri(uri)
    try:
        normalized_expected = normalize_sha256(expected_sha256)
    except ValueError as exc:
        raise AssetResolutionError(
            f"{exc} for {uri}",
            reason="invalid_hash",
            uri=uri,
        ) from exc

    root = roots.get(reference.workspace)
    if root is None:
        if require_configured:
            raise AssetResolutionError(
                f"workspace {reference.workspace!r} is not configured for {uri}",
                reason="workspace_unconfigured",
                uri=uri,
            )
        return None

    resolved_root = root.expanduser().resolve(strict=False)
    parts = reference.relative_path.parts
    direct = resolved_root.joinpath(*parts)

    # Always validate containment of the requested path and its prefixes first
    # so symlinked directories/files pointing outside the workspace fail closed.
    prefix = resolved_root
    for segment in parts:
        prefix = prefix / segment
        if os.path.lexists(prefix):
            _ensure_within_workspace(prefix, resolved_root, uri)
    _ensure_within_workspace(direct, resolved_root, uri)

    # 1. Exact path match.
    if os.path.lexists(direct):
        return _verify_file_candidate(
            uri=uri,
            workspace=reference.workspace,
            requested_path=direct,
            candidate=direct,
            resolved_root=resolved_root,
            match_kind="exact",
            expected_sha256=normalized_expected,
            expected_size_bytes=expected_size_bytes,
            enforce_filename_digest=True,
        )

    # 2. Walk parent directories allowing exact or unique canonical Unicode segments.
    current = resolved_root
    used_unicode_parent = False
    for segment in parts[:-1]:
        exact_child = current / segment
        if os.path.lexists(exact_child):
            resolved_child = _ensure_within_workspace(exact_child, resolved_root, uri)
            if not resolved_child.is_dir():
                raise AssetResolutionError(
                    f"external asset parent is not a directory: {uri}",
                    reason="missing",
                    uri=uri,
                )
            current = resolved_child
            continue

        if not current.is_dir():
            raise AssetResolutionError(
                f"external asset does not exist: {uri}",
                reason="missing",
                uri=uri,
            )
        segment_nfc = unicodedata.normalize("NFC", segment)
        matches = sorted(
            (
                entry
                for entry in current.iterdir()
                if unicodedata.normalize("NFC", entry.name) == segment_nfc
            ),
            key=lambda p: p.name,
        )
        if len(matches) > 1:
            raise AssetResolutionError(
                f"ambiguous canonical Unicode directory candidates for {uri}: "
                f"{', '.join(p.name for p in matches)}",
                reason="ambiguous_match",
                uri=uri,
                candidates=tuple(matches),
            )
        if not matches:
            raise AssetResolutionError(
                f"external asset does not exist: {uri}",
                reason="missing",
                uri=uri,
            )
        resolved_child = _ensure_within_workspace(matches[0], resolved_root, uri)
        if not resolved_child.is_dir():
            raise AssetResolutionError(
                f"external asset parent is not a directory: {uri}",
                reason="missing",
                uri=uri,
            )
        used_unicode_parent = True
        current = resolved_child

    if not current.is_dir():
        raise AssetResolutionError(
            f"external asset does not exist: {uri}",
            reason="missing",
            uri=uri,
        )

    leaf = parts[-1]
    exact_leaf = current / leaf
    if os.path.lexists(exact_leaf):
        return _verify_file_candidate(
            uri=uri,
            workspace=reference.workspace,
            requested_path=direct,
            candidate=exact_leaf,
            resolved_root=resolved_root,
            match_kind="unicode_equivalent" if used_unicode_parent else "exact",
            expected_sha256=normalized_expected,
            expected_size_bytes=expected_size_bytes,
            enforce_filename_digest=True,
        )

    # 2b. Canonical Unicode equivalent for the leaf filename in the resolved parent.
    leaf_nfc = unicodedata.normalize("NFC", leaf)
    unicode_matches = sorted(
        (
            entry
            for entry in current.iterdir()
            if unicodedata.normalize("NFC", entry.name) == leaf_nfc
        ),
        key=lambda p: p.name,
    )
    if len(unicode_matches) > 1:
        raise AssetResolutionError(
            f"ambiguous canonical Unicode filename candidates for {uri}: "
            f"{', '.join(p.name for p in unicode_matches)}",
            reason="ambiguous_match",
            uri=uri,
            candidates=tuple(unicode_matches),
        )
    if len(unicode_matches) == 1:
        return _verify_file_candidate(
            uri=uri,
            workspace=reference.workspace,
            requested_path=direct,
            candidate=unicode_matches[0],
            resolved_root=resolved_root,
            match_kind="unicode_equivalent",
            expected_sha256=normalized_expected,
            expected_size_bytes=expected_size_bytes,
            enforce_filename_digest=True,
        )

    # 3. Content-addressed SHA-256 extension-variant resolution in the same parent directory.
    parsed_leaf = parse_content_addressed_name(leaf)
    if parsed_leaf is not None:
        leaf_digest, _leaf_ext = parsed_leaf
        if normalized_expected is not None and normalized_expected != leaf_digest:
            raise AssetResolutionError(
                f"declared SHA-256 {normalized_expected} does not match content-addressed "
                f"URI digest {leaf_digest} for {uri}",
                reason="hash_mismatch",
                uri=uri,
            )
        target_digest = normalized_expected or leaf_digest
        variant_matches = sorted(
            (
                entry
                for entry in current.iterdir()
                if not entry.name.startswith(".")
                and (parsed := parse_content_addressed_name(entry.name)) is not None
                and parsed[0] == target_digest
            ),
            key=lambda p: p.name,
        )
        if len(variant_matches) > 1:
            raise AssetResolutionError(
                f"ambiguous content-addressed attachment variants for {uri}: "
                f"{', '.join(p.name for p in variant_matches)}",
                reason="ambiguous_match",
                uri=uri,
                candidates=tuple(variant_matches),
            )
        if len(variant_matches) == 1:
            return _verify_file_candidate(
                uri=uri,
                workspace=reference.workspace,
                requested_path=direct,
                candidate=variant_matches[0],
                resolved_root=resolved_root,
                match_kind="extension_variant",
                expected_sha256=target_digest,
                expected_size_bytes=expected_size_bytes,
                enforce_filename_digest=True,
            )

    raise AssetResolutionError(
        f"external asset does not exist: {uri}",
        reason="missing",
        uri=uri,
    )


def asset_uri(workspace: str, relative_path: str) -> str:
    return parse_asset_uri(f"bwasset://{workspace}/{relative_path}").uri
