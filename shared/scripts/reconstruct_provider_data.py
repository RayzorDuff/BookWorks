#!/usr/bin/env python3
"""Restricted pilot for non-destructive reconstruction of provider-reproducible data and imagery (#2).

Pilot scope and safety boundaries:
  - Classifies records into: original, provider_reproducible, generated, or unresolved.
  - Non-replayable evidence/provider rules cannot be overridden by an explicit class.
  - Protects all configured external asset/artifact workspaces, collection directories,
    input manifests, and existing report files against overlap or overwrite.
  - Explicitly restricted to dry-run and offline synthetic-fixture execution: live
    upstream provider execution is rejected until providers implement enforceable
    streaming transfer-size, timeout, and rate bounds.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import sys
import time
from typing import Any, Callable, Iterable
import uuid

from jsonschema import Draft202012Validator
import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ENGINE_ROOT / "shared" / "schemas" / "reproducibility-receipt.schema.json"
for candidate in (ENGINE_ROOT / "shared" / "scripts", ENGINE_ROOT / "shared", ENGINE_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from asset_workspaces import WorkspaceConfigError, load_asset_roots  # noqa: E402
from engine_context import collection_root, local_config_path  # noqa: E402
from providers import (  # noqa: E402
    AcquisitionProvider,
    AcquisitionRequest,
    ProviderError,
    provider_registry,
)
from providers.base import ProviderSchemaError  # noqa: E402

CLASSIFICATIONS = ("original", "provider_reproducible", "generated", "unresolved")

# Non-replayable providers and primary evidence types (never overridden by explicit class).
ORIGINAL_PROVIDERS = {"gmail", "manual"}
ORIGINAL_DOCUMENT_TYPES = {
    "email",
    "attachment",
    "correspondence",
    "deed",
    "contract",
    "invoice",
    "receipt",
    "legal_filing",
    "personal_record",
    "photograph",
}
RESTRICTED_SENSITIVITIES = {"private", "restricted", "confidential"}
GENERATED_INTAKE_METHODS = {
    "generated_map",
    "build_book.py",
    "render_generated_content.py",
    "generate_property_parcel_context_maps.py",
    "publication_cover.py",
}

# Explicit allowlist of read-only public data/imagery operations eligible for pilot replay.
ALLOWED_REPLAY_OPERATIONS = {
    "describe_layer",
    "query_geometry",
    "query_bbox",
    "query_point",
    "query_radius",
    "download_features",
    "download_dataset",
    "download_raster",
    "download_document",
    "download_report",
    "download_map",
    "isochrone",
}

FORBIDDEN_PARAM_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "api_key",
    "apikey",
    "password",
    "passwd",
    "secret",
    "client_secret",
    "oauth",
    "authorization",
    "cookie",
    "cookies",
    "credentials",
    "private_key",
}
PATH_LIKE_PARAM_KEYS = {
    "path",
    "file",
    "filepath",
    "archive_root",
    "output_path",
    "local_path",
    "destination",
    "workspace_path",
}

REPRODUCIBLE_LIMITATIONS = [
    "Restricted pilot: live upstream execution is disabled until providers implement enforceable streaming transfer-byte, timeout, and rate limits.",
    "Private correspondence, human-curated review worksheets, authenticated sources, and original evidence are never reconstructed.",
    "Readable outputs whose bytes differ from baseline are marked content_changed / changed_requires_review and require human review; format validity alone does not prove an upstream change is legitimate.",
    "Portals requiring interactive login, CAPTCHAs, or proprietary imagery without redistribution rights are excluded from automated reconstruction.",
]

PROVIDER_ATTRIBUTION: dict[str, dict[str, Any]] = {
    "usda-naip": {
        "license": "Public domain (U.S. federal work, USDA FSA NAIP)",
        "attribution": "USDA Farm Service Agency — National Agriculture Imagery Program (NAIP)",
        "redistribution_allowed": True,
    },
    "usda-cdl": {
        "license": "Public domain (U.S. federal work, USDA NASS)",
        "attribution": "USDA National Agricultural Statistics Service — Cropland Data Layer",
        "redistribution_allowed": True,
    },
    "usda-ssurgo": {
        "license": "Public domain (U.S. federal work, USDA NRCS)",
        "attribution": "USDA Natural Resources Conservation Service — SSURGO",
        "redistribution_allowed": True,
    },
    "usgs-3dep": {
        "license": "Public domain (U.S. federal work, USGS)",
        "attribution": "U.S. Geological Survey — 3D Elevation Program (3DEP)",
        "redistribution_allowed": True,
    },
    "usgs-3dhp": {
        "license": "Public domain (U.S. federal work, USGS)",
        "attribution": "U.S. Geological Survey — 3D Hydrography Program (3DHP)",
        "redistribution_allowed": True,
    },
    "fema-nfhl": {
        "license": "Public domain (U.S. federal work, FEMA)",
        "attribution": "Federal Emergency Management Agency — National Flood Hazard Layer (NFHL)",
        "redistribution_allowed": True,
    },
    "usfws-nwi": {
        "license": "Public domain (U.S. federal work, USFWS)",
        "attribution": "U.S. Fish and Wildlife Service — National Wetlands Inventory (NWI)",
        "redistribution_allowed": True,
    },
    "noaa-swdi": {
        "license": "Public domain (U.S. federal work, NOAA NCEI)",
        "attribution": "NOAA National Centers for Environmental Information — SWDI",
        "redistribution_allowed": True,
    },
}

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RECEIPT_VALIDATOR: Draft202012Validator | None = None


class ReconstructionError(RuntimeError):
    """Fail-closed error for unsafe reconstruction configuration, scope, or containment violations."""


def _receipt_validator() -> Draft202012Validator:
    global _RECEIPT_VALIDATOR
    if _RECEIPT_VALIDATOR is None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        _RECEIPT_VALIDATOR = Draft202012Validator(schema)
    return _RECEIPT_VALIDATOR


def validate_receipt_schema(receipt: dict[str, Any]) -> None:
    errors = sorted(
        _receipt_validator().iter_errors(receipt),
        key=lambda err: list(err.absolute_path),
    )
    if errors:
        detail = "; ".join(f"{'.'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors[:5])
        raise ReconstructionError(f"Reproducibility receipt failed schema validation: {detail}")


@dataclass(frozen=True)
class ExecutionBounds:
    max_items: int = 10
    max_bytes: int = 25 * 1024 * 1024
    max_seconds: float = 120.0
    min_interval_seconds: float = 0.5

    def validate(self) -> None:
        if self.max_items < 1:
            raise ReconstructionError("max_items must be >= 1")
        if self.max_bytes < 1:
            raise ReconstructionError("max_bytes must be >= 1")
        if self.max_seconds < 0:
            raise ReconstructionError("max_seconds must be >= 0")
        if self.min_interval_seconds < 0:
            raise ReconstructionError("min_interval_seconds must be >= 0")

    def as_dict(self) -> dict[str, Any]:
        return {
            "max_items": self.max_items,
            "max_bytes": self.max_bytes,
            "max_seconds": self.max_seconds,
            "min_interval_seconds": self.min_interval_seconds,
        }


@dataclass(frozen=True)
class ReconstructionTarget:
    record_id: str
    classification: str
    provider: str | None = None
    operation: str | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    job_id: str | None = None
    source_document_id: str | None = None
    source_uri: str | None = None
    # Mapping of expected output relative path (or filename) -> {sha256, size_bytes?, snapshot?}
    expected_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    rights_and_attribution: dict[str, Any] | None = None
    privacy_sensitivity: str | None = None
    document_type: str | None = None
    notes: tuple[str, ...] = ()
    aoi: dict[str, Any] | None = None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def default_attribution(provider_name: str | None, override: dict[str, Any] | None = None) -> dict[str, Any]:
    base = dict(
        PROVIDER_ATTRIBUTION.get(
            provider_name or "",
            {
                "license": None,
                "attribution": (
                    f"Upstream provider '{provider_name}' (verify source terms before redistribution)"
                    if provider_name
                    else "Original or unresolved source (retain existing rights metadata)"
                ),
                "redistribution_allowed": None,
            },
        )
    )
    if override:
        base.update({k: v for k, v in override.items() if k in {"license", "attribution", "redistribution_allowed"}})
        notes = list(override.get("notes") or [])
    else:
        notes = []
    base.setdefault("notes", notes)
    if not isinstance(base["notes"], list):
        base["notes"] = [str(base["notes"])]
    return base


def validate_replay_parameters(parameters: Any) -> list[str]:
    """Validate provider parameters against credentials, auth fields, and local path escapes."""
    if not isinstance(parameters, dict):
        return ["parameters must be a mapping"]
    issues: list[str] = []

    def walk(obj: Any, prefix: str = "") -> None:
        if isinstance(obj, dict):
            for raw_key, val in obj.items():
                key = str(raw_key)
                key_lower = key.lower()
                dotted = f"{prefix}.{key}" if prefix else key
                if key_lower in FORBIDDEN_PARAM_KEYS or any(
                    marker in key_lower for marker in ("token", "secret", "password", "cookie", "oauth", "credential")
                ):
                    issues.append(f"parameter {dotted!r} looks like an authentication or secret field")
                    continue
                if key_lower in PATH_LIKE_PARAM_KEYS and isinstance(val, str):
                    if val.startswith(("/", "\\")) or ".." in Path(val.replace("\\", "/")).parts:
                        issues.append(f"parameter {dotted!r} contains an unsafe absolute or traversal path")
                walk(val, dotted)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                walk(item, f"{prefix}[{idx}]")

    walk(parameters)
    return issues


def classify_source_record(
    record: dict[str, Any],
    *,
    registered_providers: dict[str, AcquisitionProvider] | None = None,
) -> tuple[str, list[str]]:
    """Classify one catalog record or acquisition job; non-replayable rules cannot be overridden."""
    providers = registered_providers if registered_providers is not None else provider_registry()
    notes: list[str] = []

    provenance = record.get("provenance") if isinstance(record.get("provenance"), dict) else {}
    facts = record.get("facts") if isinstance(record.get("facts"), dict) else {}
    privacy = record.get("privacy") if isinstance(record.get("privacy"), dict) else {}
    record_type = str(record.get("record_type") or "")

    sensitivity = str(privacy.get("sensitivity") or "").strip().lower()
    doc_type = str(facts.get("document_type") or "").strip().lower()
    intake_method = str(provenance.get("intake_method") or "").strip()
    acquired_from = str(provenance.get("acquired_from") or "").strip()
    explicit = record.get("reproducibility_class") or provenance.get("reproducibility_class")

    # 1. Hard non-replayable exclusions take precedence over any explicit class.
    provider_name = ""
    operation = ""
    parameters: Any = None
    if record_type == "acquisition_job":
        provider_name = str(record.get("provider") or "").strip()
        operation = str(record.get("operation") or "").strip()
        parameters = record.get("parameters")
    else:
        replay = provenance.get("acquisition") if isinstance(provenance.get("acquisition"), dict) else None
        if replay:
            provider_name = str(replay.get("provider") or acquired_from or "").strip()
            operation = str(replay.get("operation") or "").strip()
            parameters = replay.get("parameters")

    if provider_name in ORIGINAL_PROVIDERS or acquired_from in ORIGINAL_PROVIDERS or doc_type in ORIGINAL_DOCUMENT_TYPES:
        notes.append("Primary/original evidence or non-replayable provider; retain unchanged (cannot override).")
        return "original", notes

    if sensitivity in RESTRICTED_SENSITIVITIES:
        notes.append(f"Privacy sensitivity {sensitivity!r} excludes automated public provider replay.")
        return "original" if doc_type else "unresolved", notes

    if intake_method in GENERATED_INTAKE_METHODS or doc_type in {"generated_map", "generated_output"}:
        notes.append(f"Derived engine output (intake_method={intake_method or 'generated'}).")
        return "generated", notes

    # Allow explicit non-replayable classifications ('original', 'generated', 'unresolved').
    if isinstance(explicit, str) and explicit in {"original", "generated", "unresolved"}:
        notes.append(f"Explicitly classified as {explicit}.")
        return explicit, notes

    # 2. Evaluate eligibility for provider_reproducible strictly against allowlist + registry + parameters.
    if provider_name:
        provider = providers.get(provider_name)
        if provider is None:
            notes.append(f"Unknown or retired provider '{provider_name}'.")
            return "unresolved", notes
        if operation not in ALLOWED_REPLAY_OPERATIONS:
            notes.append(f"Operation '{operation}' is not in the approved public replay allowlist.")
            return "unresolved", notes
        if operation not in provider.supported_operations:
            notes.append(f"Operation '{operation}' is not supported by provider '{provider_name}'.")
            return "unresolved", notes
        param_issues = validate_replay_parameters(parameters)
        if param_issues:
            notes.append("Invalid replay parameters: " + "; ".join(param_issues))
            return "unresolved", notes
        notes.append(f"Replayable via approved public provider operation '{provider_name}.{operation}'.")
        return "provider_reproducible", notes

    if acquired_from in providers and acquired_from not in ORIGINAL_PROVIDERS:
        notes.append(
            f"Acquired from '{acquired_from}' but lacks structured operation/parameters for automated replay."
        )
        return "unresolved", notes

    notes.append("Insufficient provenance to classify safely as original, provider-reproducible, or generated.")
    return "unresolved", notes


def _baseline_outputs_from_artifacts(artifacts: Any) -> dict[str, dict[str, Any]]:
    expected: dict[str, dict[str, Any]] = {}
    if not isinstance(artifacts, list):
        return expected
    for idx, item in enumerate(artifacts, start=1):
        if not isinstance(item, dict):
            continue
        raw_name = item.get("relative_path") or item.get("original_filename") or item.get("path") or item.get("uri")
        if isinstance(raw_name, str) and raw_name.strip():
            key = Path(raw_name.strip()).name
        else:
            key = f"artifact-{idx}"
        sha = item.get("sha256")
        size = item.get("size_bytes")
        entry: dict[str, Any] = {
            "sha256": str(sha).lower() if isinstance(sha, str) and SHA256_RE.fullmatch(sha.strip().lower()) else None,
            "size_bytes": size if isinstance(size, int) and size >= 0 else None,
        }
        expected[key] = entry
    return expected


def target_from_job(
    job: dict[str, Any],
    *,
    registered_providers: dict[str, AcquisitionProvider] | None = None,
) -> ReconstructionTarget:
    classification, notes = classify_source_record(job, registered_providers=registered_providers)
    job_id = str(job.get("id") or "unnamed-job")
    artifacts = job.get("artifacts") if isinstance(job.get("artifacts"), list) else []
    first_artifact = artifacts[0] if artifacts and isinstance(artifacts[0], dict) else {}
    source_uri = first_artifact.get("uri") or first_artifact.get("path")
    privacy = job.get("privacy") if isinstance(job.get("privacy"), dict) else {}
    return ReconstructionTarget(
        record_id=job_id,
        classification=classification,
        provider=str(job.get("provider") or "") or None,
        operation=str(job.get("operation") or "") or None,
        parameters=dict(job.get("parameters") or {}) if isinstance(job.get("parameters"), dict) else {},
        job_id=job_id,
        source_uri=str(source_uri) if isinstance(source_uri, str) else None,
        expected_outputs=_baseline_outputs_from_artifacts(artifacts),
        rights_and_attribution=(
            job.get("rights_and_attribution") if isinstance(job.get("rights_and_attribution"), dict) else None
        ),
        privacy_sensitivity=str(privacy.get("sensitivity") or "") or None,
        notes=tuple(notes),
    )


def discover_protected_roots(
    collection_dir: Path,
    *,
    config_path: Path | None = None,
    input_paths: Iterable[Path] = (),
) -> list[Path]:
    """Collect every configured external workspace, artifact root, collection dir, and input path."""
    protected: list[Path] = []
    base = collection_dir.expanduser().resolve(strict=False)
    for rel in ("archive", "sources", "catalogs", "publications", "research"):
        protected.append(base / rel)

    cfg = config_path or local_config_path(base)
    if cfg.is_file():
        try:
            asset_roots = load_asset_roots(cfg)
            protected.extend(asset_roots.values())
        except WorkspaceConfigError as exc:
            raise ReconstructionError(f"Unable to load asset_roots from {cfg}: {exc}") from exc
        try:
            data = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ReconstructionError(f"Unable to read local config {cfg}: {exc}") from exc
        if isinstance(data, dict):
            if isinstance(data.get("artifact_root"), str) and data["artifact_root"].strip():
                protected.append(Path(data["artifact_root"]).expanduser())
            if isinstance(data.get("artifact_roots"), dict):
                for raw in data["artifact_roots"].values():
                    if isinstance(raw, str) and raw.strip():
                        protected.append(Path(raw).expanduser())
            if isinstance(data.get("artifact_fallback_roots"), list):
                for raw in data["artifact_fallback_roots"]:
                    if isinstance(raw, str) and raw.strip():
                        protected.append(Path(raw).expanduser())

    for item in input_paths:
        protected.append(Path(item).expanduser())

    unique: list[Path] = []
    seen: set[Path] = set()
    for path in protected:
        resolved = path.resolve(strict=False)
        if resolved not in seen:
            seen.add(resolved)
            unique.append(resolved)
    return unique


def _paths_overlap(a: Path, b: Path) -> bool:
    ra = a.expanduser().resolve(strict=False)
    rb = b.expanduser().resolve(strict=False)
    for child, parent in ((ra, rb), (rb, ra)):
        try:
            child.relative_to(parent)
            return True
        except ValueError:
            continue
    return False


def ensure_safe_staging_root(
    staging_root: Path,
    *,
    protected_roots: Iterable[Path] = (),
) -> Path:
    raw = staging_root.expanduser()
    resolved_staging = raw.resolve(strict=False)
    # Check both the final resolved target and any intermediate symlinked parent component.
    resolved_protected = [Path(p).expanduser().resolve(strict=False) for p in protected_roots]
    for protected in resolved_protected:
        if _paths_overlap(resolved_staging, protected):
            raise ReconstructionError(
                f"Staging root {resolved_staging} overlaps protected path {protected}; "
                "reconstruct into a dedicated isolated staging workspace only."
            )
    return resolved_staging


def validate_report_path(
    report_path: Path,
    *,
    protected_roots: Iterable[Path] = (),
) -> Path:
    """Validate that a report output path is non-destructive and outside all protected roots."""
    raw = report_path.expanduser()
    if os.path.lexists(raw) or raw.exists():
        raise ReconstructionError(
            f"Refusing to overwrite existing report path {raw}; provide a new, nonexistent file path."
        )
    resolved = raw.resolve(strict=False)
    if os.path.lexists(resolved) or resolved.exists():
        raise ReconstructionError(
            f"Refusing to overwrite existing report path {resolved}; provide a new, nonexistent file path."
        )
    for protected in protected_roots:
        if _paths_overlap(resolved, Path(protected)):
            raise ReconstructionError(
                f"Report path {resolved} overlaps protected path {Path(protected).expanduser().resolve(strict=False)}."
            )
    return resolved


def write_report_exclusive(report_path: Path, report: dict[str, Any], *, protected_roots: Iterable[Path] = ()) -> Path:
    resolved = validate_report_path(report_path, protected_roots=protected_roots)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    # Re-verify parent resolution after mkdir against symlinks.
    validate_report_path(resolved, protected_roots=protected_roots)
    body = (
        json.dumps(report, indent=2)
        if resolved.suffix.lower() == ".json"
        else yaml.safe_dump(report, sort_keys=False, allow_unicode=True)
    )
    try:
        with resolved.open("x", encoding="utf-8") as handle:
            handle.write(body)
    except FileExistsError as exc:
        raise ReconstructionError(f"Refusing to overwrite existing report path: {resolved}") from exc
    return resolved


def _ensure_within(candidate: Path, boundary: Path) -> Path:
    resolved = candidate.resolve(strict=False)
    resolved_boundary = boundary.resolve(strict=False)
    try:
        resolved.relative_to(resolved_boundary)
    except ValueError as exc:
        raise ReconstructionError(
            f"Path escapes staging boundary ({resolved_boundary}): {candidate}"
        ) from exc
    return resolved


def _normalize_baseline_map(expected_outputs: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    normalized: dict[str, dict[str, Any]] = {}
    for key, info in sorted(expected_outputs.items()):
        if not isinstance(info, dict):
            continue
        sha = info.get("sha256")
        size = info.get("size_bytes")
        normalized[str(key)] = {
            "sha256": str(sha).lower() if isinstance(sha, str) and SHA256_RE.fullmatch(sha.strip().lower()) else None,
            "size_bytes": size if isinstance(size, int) and size >= 0 else None,
        }
    return normalized


def _match_baseline_key(
    rel_path: str,
    expected_outputs: dict[str, dict[str, Any]],
    matched_keys: set[str],
) -> tuple[str | None, dict[str, Any] | None]:
    if rel_path in expected_outputs and rel_path not in matched_keys:
        return rel_path, expected_outputs[rel_path]
    basename = Path(rel_path).name
    if basename in expected_outputs and basename not in matched_keys:
        return basename, expected_outputs[basename]
    return None, None


def _compare_output(
    path: Path,
    *,
    baseline: dict[str, Any] | None,
) -> tuple[str, str | None]:
    """Compare one staged output against its own baseline entry."""
    actual_sha = sha256_file(path)
    actual_size = path.stat().st_size
    if not baseline or not baseline.get("sha256"):
        return "unverified_new", "No baseline SHA-256 recorded for this output."

    expected_sha = str(baseline["sha256"]).lower()
    expected_size = baseline.get("size_bytes")
    if actual_sha == expected_sha and (expected_size is None or actual_size == expected_size):
        return "exact_match", None

    # Validate format so corrupt/unreadable outputs fail closed rather than looking like content changes.
    suffix = path.suffix.lower()
    raw = path.read_bytes()
    if suffix == ".json":
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderSchemaError(f"Reconstructed JSON artifact {path.name} is unreadable: {exc}") from exc
        snapshot = baseline.get("snapshot")
        if isinstance(snapshot, dict) and isinstance(parsed, dict):
            changed_keys = sorted(
                k for k in set(snapshot) | set(parsed) if snapshot.get(k) != parsed.get(k)
            )
            return (
                "content_changed",
                f"Readable JSON bytes differ from baseline (top-level keys: {', '.join(changed_keys) or 'nested'}); requires human review.",
            )
        return "content_changed", "Readable JSON bytes differ from baseline; requires human review."

    if suffix == ".png":
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ProviderSchemaError(f"Reconstructed PNG imagery {path.name} failed signature verification")
        return "content_changed", f"Readable PNG bytes ({len(raw)} bytes) differ from baseline; requires human review."

    if suffix in {".tif", ".tiff"}:
        if not (raw.startswith(b"II*\x00") or raw.startswith(b"MM\x00*")):
            raise ProviderSchemaError(f"Reconstructed TIFF imagery {path.name} failed signature verification")
        return "content_changed", f"Readable TIFF bytes ({len(raw)} bytes) differ from baseline; requires human review."

    return "content_changed", f"Output bytes ({len(raw)} bytes) differ from baseline; requires human review."


def _check_existing_staging_state(
    receipt_path: Path,
    target_dir: Path,
    *,
    expected_provider: str,
    expected_provider_version: str,
    expected_operation: str,
    expected_parameters: dict[str, Any],
    expected_baseline: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any] | None, str | None]:
    """Inspect existing staging files/receipt.

    Returns ``("absent", None, None)``, ``("reuse", receipt, None)``, or
    ``("invalid", None, reason)`` — refusing to overwrite pre-existing invalid state.
    """
    has_receipt = os.path.lexists(receipt_path)
    has_dir = os.path.lexists(target_dir)
    if not has_receipt and not has_dir:
        return "absent", None, None
    if has_dir and not has_receipt:
        return "invalid", None, "Existing staging directory has no reproducibility receipt; refusing to overwrite."
    if not receipt_path.is_file():
        return "invalid", None, "Existing receipt path is not a regular file; refusing to overwrite."

    try:
        existing = yaml.safe_load(receipt_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return "invalid", None, f"Existing receipt is unreadable ({exc}); refusing to overwrite."
    if not isinstance(existing, dict):
        return "invalid", None, "Existing receipt is not a YAML mapping; refusing to overwrite."

    try:
        validate_receipt_schema(existing)
    except ReconstructionError as exc:
        return "invalid", None, f"Existing receipt failed schema validation ({exc}); refusing to overwrite."

    if existing.get("reproducibility_status") not in {"verified_exact", "changed_requires_review", "unverified_staged"}:
        return (
            "invalid",
            None,
            f"Existing receipt has non-reusable status {existing.get('reproducibility_status')!r}; refusing to overwrite.",
        )

    existing_baseline = (existing.get("provenance") or {}).get("baseline_outputs")
    if (
        existing.get("provider") != expected_provider
        or existing.get("provider_version") != expected_provider_version
        or existing.get("operation") != expected_operation
        or existing.get("parameters") != expected_parameters
        or existing_baseline != expected_baseline
    ):
        return (
            "invalid",
            None,
            "Existing receipt metadata/provider_version/parameters/baseline differ from current target; refusing to overwrite.",
        )

    if not target_dir.is_dir():
        return "invalid", None, "Existing receipt has no matching staging directory; refusing to overwrite."

    outputs = existing.get("outputs") or []
    recorded_files: set[Path] = set()
    for output in outputs:
        if output.get("comparison_status") == "missing_expected":
            return "invalid", None, "Existing receipt recorded missing outputs; refusing to reuse."
        rel = output.get("relative_path")
        expected_sha = output.get("sha256")
        expected_size = output.get("size_bytes")
        if not isinstance(rel, str) or not isinstance(expected_sha, str) or not isinstance(expected_size, int):
            return "invalid", None, "Existing receipt output metadata is incomplete; refusing to overwrite."
        candidate = _ensure_within(target_dir / rel, target_dir)
        if not candidate.is_file():
            return "invalid", None, f"Existing staged output {rel!r} is missing; refusing to overwrite."
        if candidate.stat().st_size != expected_size or sha256_file(candidate) != expected_sha:
            return "invalid", None, f"Existing staged output {rel!r} fails integrity verification; refusing to overwrite."
        recorded_files.add(candidate.resolve())

    # Reject unexpected extra files inside target_dir.
    actual_files = {p.resolve() for p in target_dir.rglob("*") if p.is_file()}
    if actual_files != recorded_files:
        return "invalid", None, "Existing staging directory contains unexpected files; refusing to overwrite."

    return "reuse", existing, None


def _finalize_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    validate_receipt_schema(receipt)
    return receipt


def _enforce_target_eligibility(
    target: ReconstructionTarget,
    registry: dict[str, AcquisitionProvider],
) -> tuple[str, list[str]]:
    """Defense-in-depth classification check inside reconstruct_stage."""
    notes = list(target.notes)
    if (
        (target.provider or "") in ORIGINAL_PROVIDERS
        or (target.document_type or "").lower() in ORIGINAL_DOCUMENT_TYPES
    ):
        notes.append("Enforced non-replayable original evidence rule.")
        return "original", notes
    if (target.privacy_sensitivity or "").lower() in RESTRICTED_SENSITIVITIES:
        notes.append("Restricted sensitivity cannot be replayed via public providers.")
        return "unresolved", notes
    if target.classification != "provider_reproducible":
        return target.classification, notes
    if not target.provider or target.provider not in registry:
        notes.append(f"Provider {target.provider!r} is not registered.")
        return "unresolved", notes
    provider = registry[target.provider]
    if not target.operation or target.operation not in ALLOWED_REPLAY_OPERATIONS:
        notes.append(f"Operation {target.operation!r} is not allowed for replay.")
        return "unresolved", notes
    if target.operation not in provider.supported_operations:
        notes.append(f"Operation {target.operation!r} is not supported by {provider.name!r}.")
        return "unresolved", notes
    param_issues = validate_replay_parameters(target.parameters)
    if param_issues:
        notes.append("Rejected unsafe parameters: " + "; ".join(param_issues))
        return "unresolved", notes
    return "provider_reproducible", notes


def _validate_offline_fixture_registry(providers: Any) -> dict[str, AcquisitionProvider]:
    """Validate an explicitly injected offline fixture registry for trusted test-only execution.

    Refuses ``None``, empty mappings, non-provider values, and production provider classes
    defined under ``providers.*`` / ``shared.providers.*`` before any lookup or staging write.
    """
    if not isinstance(providers, dict) or not providers:
        raise ReconstructionError(
            "Synthetic execution requires an explicitly injected non-empty offline fixture "
            "registry (providers={...}); the production provider registry cannot be selected."
        )
    validated: dict[str, AcquisitionProvider] = {}
    for name, provider in providers.items():
        if not isinstance(name, str) or not name.strip():
            raise ReconstructionError("Offline fixture registry keys must be non-empty strings.")
        if not isinstance(provider, AcquisitionProvider):
            raise ReconstructionError(
                f"Offline fixture registry entry {name!r} must be an AcquisitionProvider instance."
            )
        module_name = type(provider).__module__ or ""
        if (
            module_name == "providers"
            or module_name.startswith("providers.")
            or module_name == "shared.providers"
            or module_name.startswith("shared.providers.")
        ):
            raise ReconstructionError(
                f"Refusing to execute production provider {type(provider).__name__!r} "
                f"({module_name}) in synthetic_mode; inject an offline test fixture instead."
            )
        validated[name] = provider
    return validated


def reconstruct_stage(
    targets: list[ReconstructionTarget],
    *,
    staging_root: Path,
    protected_roots: Iterable[Path] = (),
    execute: bool = False,
    bounds: ExecutionBounds | None = None,
    providers: dict[str, AcquisitionProvider] | None = None,
    synthetic_mode: bool = False,
    now_factory: Callable[[], datetime] | None = None,
    monotonic_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run the restricted non-destructive reconstruction pilot and return a verification report.

    Execution contract:
      - ``execute=False`` (default): dry-run planning only; may inspect ``provider_registry()``
        metadata when ``providers`` is omitted, and performs zero acquisitions or staging writes.
      - ``execute=True, synthetic_mode=False``: rejected in this restricted pilot because
        upstream providers do not yet enforce streaming transfer-byte, timeout, and rate bounds.
      - ``execute=True, synthetic_mode=True``: trusted test-only fixture interface. Requires an
        explicitly injected non-empty ``providers`` mapping of offline test fixtures; never falls
        back to ``provider_registry()`` and rejects production ``shared.providers.*`` classes
        before any provider lookup or staging mutation. Injected fixtures execute in-process and
        must be trusted test doubles.
    """
    active_bounds = bounds or ExecutionBounds()
    active_bounds.validate()
    resolved_staging = ensure_safe_staging_root(staging_root, protected_roots=protected_roots)

    if execute and not synthetic_mode:
        raise ReconstructionError(
            "Live upstream provider reconstruction is disabled in this restricted pilot: "
            "existing providers do not yet enforce streaming transfer-byte, timeout, and rate bounds. "
            "Run in dry-run mode or with offline synthetic fixtures."
        )

    if execute:
        # Synthetic execution path: never touch the production provider registry.
        registry = _validate_offline_fixture_registry(providers)
    else:
        registry = providers if providers is not None else provider_registry()

    clock = now_factory or (lambda: datetime.now(timezone.utc))
    mode = "dry_run" if not execute else "synthetic_fixture"

    started_at = monotonic_fn()
    receipts: list[dict[str, Any]] = []
    processed_reproducible = 0
    total_bytes_written = 0
    attempted_calls = 0

    for target in targets:
        if not SAFE_ID_RE.fullmatch(target.record_id):
            raise ReconstructionError(f"Unsafe reconstruction record_id: {target.record_id!r}")

        item_start = monotonic_fn()
        effective_class, effective_notes = _enforce_target_eligibility(target, registry)
        attribution = default_attribution(target.provider, target.rights_and_attribution)
        baseline_map = _normalize_baseline_map(target.expected_outputs)
        base_provenance = {
            "job_id": target.job_id,
            "source_document_id": target.source_document_id,
            "source_uri": target.source_uri,
            "baseline_outputs": baseline_map,
            "notes": effective_notes,
        }

        if effective_class != "provider_reproducible":
            status = "unresolved" if effective_class == "unresolved" else "skipped_non_reproducible"
            receipts.append(
                _finalize_receipt(
                    {
                        "record_type": "reproducibility_receipt",
                        "receipt_version": "1",
                        "record_id": target.record_id,
                        "classification": effective_class,
                        "reproducibility_status": status,
                        "provider": target.provider,
                        "provider_version": None,
                        "operation": target.operation,
                        "parameters": dict(target.parameters),
                        "provenance": base_provenance,
                        "retrieval": {
                            "retrieved_at": clock().astimezone(timezone.utc).isoformat(),
                            "mode": mode,
                            "elapsed_seconds": round(max(0.0, monotonic_fn() - item_start), 6),
                            "idempotent_reuse": False,
                            "limits": active_bounds.as_dict(),
                        },
                        "rights_and_attribution": attribution,
                        "outputs": [],
                        "error": None,
                        "limitations": list(REPRODUCIBLE_LIMITATIONS),
                    }
                )
            )
            continue

        provider = registry[target.provider or ""]
        assert target.operation is not None

        if processed_reproducible >= active_bounds.max_items:
            receipts.append(
                _finalize_receipt(
                    {
                        "record_type": "reproducibility_receipt",
                        "receipt_version": "1",
                        "record_id": target.record_id,
                        "classification": effective_class,
                        "reproducibility_status": "failed",
                        "provider": provider.name,
                        "provider_version": provider.version,
                        "operation": target.operation,
                        "parameters": dict(target.parameters),
                        "provenance": base_provenance,
                        "retrieval": {
                            "retrieved_at": clock().astimezone(timezone.utc).isoformat(),
                            "mode": mode,
                            "elapsed_seconds": 0.0,
                            "idempotent_reuse": False,
                            "limits": active_bounds.as_dict(),
                        },
                        "rights_and_attribution": attribution,
                        "outputs": [],
                        "error": f"item limit reached (max_items={active_bounds.max_items})",
                        "limitations": list(REPRODUCIBLE_LIMITATIONS),
                    }
                )
            )
            continue

        processed_reproducible += 1

        if not execute:
            receipts.append(
                _finalize_receipt(
                    {
                        "record_type": "reproducibility_receipt",
                        "receipt_version": "1",
                        "record_id": target.record_id,
                        "classification": effective_class,
                        "reproducibility_status": "dry_run_planned",
                        "provider": provider.name,
                        "provider_version": provider.version,
                        "operation": target.operation,
                        "parameters": dict(target.parameters),
                        "provenance": base_provenance,
                        "retrieval": {
                            "retrieved_at": clock().astimezone(timezone.utc).isoformat(),
                            "mode": "dry_run",
                            "elapsed_seconds": round(max(0.0, monotonic_fn() - item_start), 6),
                            "idempotent_reuse": False,
                            "limits": active_bounds.as_dict(),
                        },
                        "rights_and_attribution": attribution,
                        "outputs": [],
                        "error": None,
                        "limitations": list(REPRODUCIBLE_LIMITATIONS),
                    }
                )
            )
            continue

        target_dir = _ensure_within(resolved_staging / "work" / target.record_id, resolved_staging)
        receipts_dir = _ensure_within(resolved_staging / "receipts", resolved_staging)
        receipt_path = _ensure_within(receipts_dir / f"{target.record_id}.yml", receipts_dir)

        # Inspect existing staging state: strictly reuse verified receipts, NEVER overwrite invalid state.
        state, existing_receipt, invalid_reason = _check_existing_staging_state(
            receipt_path,
            target_dir,
            expected_provider=provider.name,
            expected_provider_version=provider.version,
            expected_operation=target.operation,
            expected_parameters=dict(target.parameters),
            expected_baseline=baseline_map,
        )
        if state == "reuse" and existing_receipt is not None:
            reused = dict(existing_receipt)
            reused_retrieval = dict(reused.get("retrieval") or {})
            reused_retrieval["idempotent_reuse"] = True
            reused["retrieval"] = reused_retrieval
            receipts.append(_finalize_receipt(reused))
            continue
        if state == "invalid":
            receipts.append(
                _finalize_receipt(
                    {
                        "record_type": "reproducibility_receipt",
                        "receipt_version": "1",
                        "record_id": target.record_id,
                        "classification": effective_class,
                        "reproducibility_status": "failed",
                        "provider": provider.name,
                        "provider_version": provider.version,
                        "operation": target.operation,
                        "parameters": dict(target.parameters),
                        "provenance": base_provenance,
                        "retrieval": {
                            "retrieved_at": clock().astimezone(timezone.utc).isoformat(),
                            "mode": mode,
                            "elapsed_seconds": round(max(0.0, monotonic_fn() - item_start), 6),
                            "idempotent_reuse": False,
                            "limits": active_bounds.as_dict(),
                        },
                        "rights_and_attribution": attribution,
                        "outputs": [],
                        "error": invalid_reason,
                        "limitations": list(REPRODUCIBLE_LIMITATIONS),
                    }
                )
            )
            continue

        # Check time budget before dispatch.
        if (monotonic_fn() - started_at) > active_bounds.max_seconds:
            receipts.append(
                _finalize_receipt(
                    {
                        "record_type": "reproducibility_receipt",
                        "receipt_version": "1",
                        "record_id": target.record_id,
                        "classification": effective_class,
                        "reproducibility_status": "failed",
                        "provider": provider.name,
                        "provider_version": provider.version,
                        "operation": target.operation,
                        "parameters": dict(target.parameters),
                        "provenance": base_provenance,
                        "retrieval": {
                            "retrieved_at": clock().astimezone(timezone.utc).isoformat(),
                            "mode": mode,
                            "elapsed_seconds": round(max(0.0, monotonic_fn() - item_start), 6),
                            "idempotent_reuse": False,
                            "limits": active_bounds.as_dict(),
                        },
                        "rights_and_attribution": attribution,
                        "outputs": [],
                        "error": f"time budget exceeded (max_seconds={active_bounds.max_seconds})",
                        "limitations": list(REPRODUCIBLE_LIMITATIONS),
                    }
                )
            )
            continue

        # Space EVERY attempted provider call (including after failed calls).
        if attempted_calls > 0 and active_bounds.min_interval_seconds > 0:
            sleep_fn(active_bounds.min_interval_seconds)

        # Stage into isolated temporary directory; clean up completely on any failure.
        tmp_parent = _ensure_within(resolved_staging / ".tmp", resolved_staging)
        tmp_dir = _ensure_within(tmp_parent / f"{target.record_id}-{uuid.uuid4().hex[:8]}", tmp_parent)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        receipts_dir.mkdir(parents=True, exist_ok=True)

        request = AcquisitionRequest(
            job_id=target.job_id or target.record_id,
            provider=provider.name,
            operation=target.operation,
            parameters=dict(target.parameters),
            archive_root=tmp_dir,
            dry_run=False,
            aoi=target.aoi,
        )
        try:
            attempted_calls += 1
            result = provider.execute(request)

            if (monotonic_fn() - started_at) > active_bounds.max_seconds:
                raise ProviderError(f"time budget exceeded after execution (max_seconds={active_bounds.max_seconds})")

            if result.status not in {"completed", "partial"}:
                raise ProviderError(f"provider returned non-completed status: {result.status} ({result.message})")

            # Enforce byte cap across ALL files written inside tmp_dir (not just reported artifacts).
            dir_bytes = sum(p.stat().st_size for p in tmp_dir.rglob("*") if p.is_file())
            if total_bytes_written + dir_bytes > active_bounds.max_bytes:
                raise ProviderError(f"byte limit exceeded (max_bytes={active_bounds.max_bytes})")

            outputs: list[dict[str, Any]] = []
            matched_baseline_keys: set[str] = set()
            for artifact in result.artifacts:
                safe_artifact = _ensure_within(Path(artifact), tmp_dir)
                if not safe_artifact.is_file():
                    raise ProviderError(f"provider reported non-file artifact: {artifact}")
                rel_path = safe_artifact.relative_to(tmp_dir).as_posix()
                b_key, baseline_entry = _match_baseline_key(
                    rel_path, target.expected_outputs, matched_baseline_keys
                )
                if b_key is not None:
                    matched_baseline_keys.add(b_key)
                comparison, diff_summary = _compare_output(safe_artifact, baseline=baseline_entry)
                media_type = mimetypes.guess_type(safe_artifact.name)[0] or "application/octet-stream"
                outputs.append(
                    {
                        "relative_path": rel_path,
                        "sha256": sha256_file(safe_artifact),
                        "size_bytes": safe_artifact.stat().st_size,
                        "media_type": media_type,
                        "comparison_status": comparison,
                        "expected_sha256": baseline_entry.get("sha256") if baseline_entry else None,
                        "expected_size_bytes": baseline_entry.get("size_bytes") if baseline_entry else None,
                        "diff_summary": diff_summary,
                    }
                )

            if not outputs:
                raise ProviderError("provider completed without producing any artifacts")

            # Record any declared baseline outputs that were NOT produced.
            for missing_key in sorted(set(target.expected_outputs) - matched_baseline_keys):
                entry = target.expected_outputs[missing_key]
                outputs.append(
                    {
                        "relative_path": missing_key,
                        "sha256": None,
                        "size_bytes": None,
                        "media_type": mimetypes.guess_type(missing_key)[0] or "application/octet-stream",
                        "comparison_status": "missing_expected",
                        "expected_sha256": entry.get("sha256") if isinstance(entry, dict) else None,
                        "expected_size_bytes": entry.get("size_bytes") if isinstance(entry, dict) else None,
                        "diff_summary": "Expected baseline output was not produced.",
                    }
                )

            statuses = {item["comparison_status"] for item in outputs}
            if "missing_expected" in statuses:
                repro_status = "partial"
            elif statuses == {"exact_match"} and bool(baseline_map):
                repro_status = "verified_exact"
            elif "content_changed" in statuses:
                repro_status = "changed_requires_review"
            else:
                repro_status = "unverified_staged"

            # Promote verified temporary staging directory into work/<record_id>.
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            tmp_dir.rename(target_dir)
            total_bytes_written += dir_bytes

            receipt = _finalize_receipt(
                {
                    "record_type": "reproducibility_receipt",
                    "receipt_version": "1",
                    "record_id": target.record_id,
                    "classification": effective_class,
                    "reproducibility_status": repro_status,
                    "provider": provider.name,
                    "provider_version": provider.version,
                    "operation": target.operation,
                    "parameters": dict(target.parameters),
                    "provenance": base_provenance,
                    "retrieval": {
                        "retrieved_at": clock().astimezone(timezone.utc).isoformat(),
                        "mode": mode,
                        "elapsed_seconds": round(max(0.0, monotonic_fn() - item_start), 6),
                        "idempotent_reuse": False,
                        "limits": active_bounds.as_dict(),
                    },
                    "rights_and_attribution": attribution,
                    "outputs": outputs,
                    "error": None,
                    "limitations": list(REPRODUCIBLE_LIMITATIONS),
                }
            )
            with receipt_path.open("x", encoding="utf-8") as handle:
                handle.write(yaml.safe_dump(receipt, sort_keys=False, allow_unicode=True))
            receipts.append(receipt)
        except (ProviderError, ReconstructionError, OSError) as exc:
            receipt = _finalize_receipt(
                {
                    "record_type": "reproducibility_receipt",
                    "receipt_version": "1",
                    "record_id": target.record_id,
                    "classification": effective_class,
                    "reproducibility_status": "failed",
                    "provider": provider.name,
                    "provider_version": provider.version,
                    "operation": target.operation,
                    "parameters": dict(target.parameters),
                    "provenance": base_provenance,
                    "retrieval": {
                        "retrieved_at": clock().astimezone(timezone.utc).isoformat(),
                        "mode": mode,
                        "elapsed_seconds": round(max(0.0, monotonic_fn() - item_start), 6),
                        "idempotent_reuse": False,
                        "limits": active_bounds.as_dict(),
                    },
                    "rights_and_attribution": attribution,
                    "outputs": [],
                    "error": str(exc),
                    "limitations": list(REPRODUCIBLE_LIMITATIONS),
                }
            )
            if not os.path.lexists(receipt_path):
                with receipt_path.open("x", encoding="utf-8") as handle:
                    handle.write(yaml.safe_dump(receipt, sort_keys=False, allow_unicode=True))
            receipts.append(receipt)
        finally:
            if tmp_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)
            if tmp_parent.exists() and not any(tmp_parent.iterdir()):
                tmp_parent.rmdir()

    by_class: dict[str, int] = {name: 0 for name in CLASSIFICATIONS}
    by_status: dict[str, int] = {}
    idempotent_reused = 0
    for receipt in receipts:
        cls = str(receipt["classification"])
        by_class[cls] = by_class.get(cls, 0) + 1
        st = str(receipt["reproducibility_status"])
        by_status[st] = by_status.get(st, 0) + 1
        if (receipt.get("retrieval") or {}).get("idempotent_reuse"):
            idempotent_reused += 1

    return {
        "record_type": "provider_reconstruction_report",
        "mode": mode,
        "pilot_scope": "restricted_offline_and_dry_run_only",
        "staging_root": str(resolved_staging),
        "non_destructive": True,
        "bounds": active_bounds.as_dict(),
        "usage": {
            "total_targets": len(targets),
            "reproducible_processed": processed_reproducible,
            "idempotent_reused": idempotent_reused,
            "bytes_written": total_bytes_written,
            "elapsed_seconds": round(max(0.0, monotonic_fn() - started_at), 6),
        },
        "counts_by_classification": by_class,
        "counts_by_status": dict(sorted(by_status.items())),
        "limitations": list(REPRODUCIBLE_LIMITATIONS),
        "receipts": receipts,
    }


def load_targets_from_jobs_dir(jobs_dir: Path) -> list[ReconstructionTarget]:
    if not jobs_dir.is_dir():
        return []
    targets: list[ReconstructionTarget] = []
    for path in sorted(jobs_dir.glob("*.yml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(data, dict) and data.get("record_type") == "acquisition_job":
            targets.append(target_from_job(data))
    return targets


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--jobs-dir",
        type=Path,
        help="Directory of acquisition job YAML files (defaults to <collection>/research/acquisition-queue/jobs).",
    )
    parser.add_argument(
        "--staging-root",
        type=Path,
        required=True,
        help="Dedicated empty output directory for staged reconstruction (must not overlap protected paths).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Optional .bookworks.local.yml override for discovering configured external roots.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Rejected for live upstream fetches in this restricted pilot; dry-run only via CLI.",
    )
    parser.add_argument("--max-items", type=int, default=10)
    parser.add_argument("--max-bytes", type=int, default=25 * 1024 * 1024)
    parser.add_argument("--max-seconds", type=float, default=120.0)
    parser.add_argument("--min-interval-seconds", type=float, default=0.5)
    parser.add_argument(
        "--report",
        type=Path,
        help="Nonexistent YAML/JSON verification report path outside all protected workspaces.",
    )
    parser.add_argument("--json", action="store_true", help="Print verification report as JSON.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    root = collection_root()
    jobs_dir = (
        args.jobs_dir.expanduser().resolve()
        if args.jobs_dir
        else root / "research" / "acquisition-queue" / "jobs"
    )
    try:
        protected = discover_protected_roots(
            root,
            config_path=args.config.expanduser().resolve() if args.config else None,
            input_paths=[jobs_dir],
        )
        # Validate staging and report destination BEFORE any execution or mutation.
        ensure_safe_staging_root(args.staging_root, protected_roots=protected)
        if args.report:
            validate_report_path(args.report, protected_roots=protected)

        targets = load_targets_from_jobs_dir(jobs_dir)
        bounds = ExecutionBounds(
            max_items=args.max_items,
            max_bytes=args.max_bytes,
            max_seconds=args.max_seconds,
            min_interval_seconds=args.min_interval_seconds,
        )
        report = reconstruct_stage(
            targets,
            staging_root=args.staging_root,
            protected_roots=protected,
            execute=args.execute,
            bounds=bounds,
            synthetic_mode=False,
        )
        if args.report:
            write_report_exclusive(args.report, report, protected_roots=protected)
    except ReconstructionError as exc:
        print(f"Reconstruction error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"Provider reconstruction ({report['mode']}): "
            f"{report['usage']['total_targets']} target(s), "
            f"counts={report['counts_by_status']}."
        )
    return 1 if report["counts_by_status"].get("failed", 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
