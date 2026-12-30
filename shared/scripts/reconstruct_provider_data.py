#!/usr/bin/env python3
"""Staged, non-destructive reconstruction of provider-reproducible datasets and imagery (#2).

Classifies records into:
  - original: irreplaceable primary evidence (retained unchanged; never overwritten)
  - provider_reproducible: public/deterministic provider outputs rebuildable from provenance
  - generated: derived outputs rebuilt by BookWorks renderers rather than upstream providers
  - unresolved: incomplete or unverifiable provenance requiring manual review

Defaults to dry-run. Live network fetches require explicit operator approval
(--execute --approve-live) and enforce item, byte, time, and rate limits.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import mimetypes
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
for candidate in (ENGINE_ROOT / "shared" / "scripts", ENGINE_ROOT / "shared", ENGINE_ROOT):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from engine_context import collection_root  # noqa: E402
from providers import (  # noqa: E402
    AcquisitionProvider,
    AcquisitionRequest,
    ProviderError,
    provider_registry,
)
from providers.base import ProviderSchemaError  # noqa: E402

CLASSIFICATIONS = ("original", "provider_reproducible", "generated", "unresolved")

# Providers whose outputs are irreplaceable private/human evidence, not public rebuilds.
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
GENERATED_INTAKE_METHODS = {
    "generated_map",
    "build_book.py",
    "render_generated_content.py",
    "generate_property_parcel_context_maps.py",
    "publication_cover.py",
}
REPRODUCIBLE_LIMITATIONS = [
    "Private correspondence, human-curated review worksheets, and original evidence are never reconstructed.",
    "Upstream public APIs and imagery mosaics can revise records over time; differing valid outputs are classified as upstream_changed rather than exact_match.",
    "Portals requiring interactive authentication, CAPTCHAs, or proprietary imagery licenses without redistribution rights are excluded from automated reconstruction.",
]

# Default public attribution guidance by well-known provider prefixes.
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


class ReconstructionError(RuntimeError):
    """Fail-closed error for unsafe reconstruction configuration or containment violations."""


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
    expected_sha256: str | None = None
    expected_snapshot: dict[str, Any] | None = None
    rights_and_attribution: dict[str, Any] | None = None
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


def classify_source_record(
    record: dict[str, Any],
    *,
    registered_providers: dict[str, AcquisitionProvider] | None = None,
) -> tuple[str, list[str]]:
    """Classify one catalog record or acquisition job into one of the four canonical classes."""
    providers = registered_providers if registered_providers is not None else provider_registry()
    notes: list[str] = []

    explicit = record.get("reproducibility_class") or (record.get("provenance") or {}).get("reproducibility_class")
    if isinstance(explicit, str) and explicit in CLASSIFICATIONS:
        notes.append(f"Explicitly classified as {explicit}.")
        return explicit, notes

    record_type = str(record.get("record_type") or "")
    if record_type == "acquisition_job":
        provider_name = str(record.get("provider") or "").strip()
        operation = str(record.get("operation") or "").strip()
        parameters = record.get("parameters")
        if provider_name in ORIGINAL_PROVIDERS:
            notes.append(f"Provider '{provider_name}' captures irreplaceable original/manual evidence.")
            return "original", notes
        provider = providers.get(provider_name)
        if provider is None:
            notes.append(f"Unknown or retired provider '{provider_name}'.")
            return "unresolved", notes
        if operation not in provider.supported_operations:
            notes.append(f"Operation '{operation}' is not supported by provider '{provider_name}'.")
            return "unresolved", notes
        if not isinstance(parameters, dict):
            notes.append("Acquisition job parameters are missing or invalid.")
            return "unresolved", notes
        notes.append(f"Replayable via registered provider '{provider_name}.{operation}'.")
        return "provider_reproducible", notes

    provenance = record.get("provenance") if isinstance(record.get("provenance"), dict) else {}
    facts = record.get("facts") if isinstance(record.get("facts"), dict) else {}
    intake_method = str(provenance.get("intake_method") or "").strip()
    doc_type = str(facts.get("document_type") or "").strip().lower()
    acquired_from = str(provenance.get("acquired_from") or "").strip()

    if intake_method in GENERATED_INTAKE_METHODS or doc_type in {"generated_map", "generated_output"}:
        notes.append(f"Derived engine output (intake_method={intake_method or 'generated'}).")
        return "generated", notes

    if doc_type in ORIGINAL_DOCUMENT_TYPES or acquired_from in ORIGINAL_PROVIDERS:
        notes.append("Primary source evidence; retain unchanged.")
        return "original", notes

    replay = provenance.get("acquisition") if isinstance(provenance.get("acquisition"), dict) else None
    if replay:
        provider_name = str(replay.get("provider") or acquired_from or "").strip()
        operation = str(replay.get("operation") or "").strip()
        parameters = replay.get("parameters")
        if provider_name in ORIGINAL_PROVIDERS:
            notes.append(f"Provider '{provider_name}' represents original evidence.")
            return "original", notes
        provider = providers.get(provider_name)
        if provider is not None and operation in provider.supported_operations and isinstance(parameters, dict):
            notes.append(f"Replayable from provenance via '{provider_name}.{operation}'.")
            return "provider_reproducible", notes
        notes.append("Acquisition provenance is incomplete or references an unavailable provider/operation.")
        return "unresolved", notes

    if acquired_from in providers and acquired_from not in ORIGINAL_PROVIDERS:
        notes.append(
            f"Acquired from '{acquired_from}' but lacks structured operation/parameters for automated replay."
        )
        return "unresolved", notes

    notes.append("Insufficient provenance to classify safely as original, provider-reproducible, or generated.")
    return "unresolved", notes


def target_from_job(
    job: dict[str, Any],
    *,
    registered_providers: dict[str, AcquisitionProvider] | None = None,
) -> ReconstructionTarget:
    classification, notes = classify_source_record(job, registered_providers=registered_providers)
    job_id = str(job.get("id") or "unnamed-job")
    artifacts = job.get("artifacts") if isinstance(job.get("artifacts"), list) else []
    first_artifact = artifacts[0] if artifacts and isinstance(artifacts[0], dict) else {}
    expected_sha = first_artifact.get("sha256")
    source_uri = first_artifact.get("uri") or first_artifact.get("path")
    return ReconstructionTarget(
        record_id=job_id,
        classification=classification,
        provider=str(job.get("provider") or "") or None,
        operation=str(job.get("operation") or "") or None,
        parameters=dict(job.get("parameters") or {}) if isinstance(job.get("parameters"), dict) else {},
        job_id=job_id,
        source_uri=str(source_uri) if isinstance(source_uri, str) else None,
        expected_sha256=str(expected_sha).lower() if isinstance(expected_sha, str) and len(expected_sha) == 64 else None,
        rights_and_attribution=(
            job.get("rights_and_attribution") if isinstance(job.get("rights_and_attribution"), dict) else None
        ),
        notes=tuple(notes),
    )


def ensure_safe_staging_root(
    staging_root: Path,
    *,
    protected_roots: list[Path] | tuple[Path, ...] = (),
) -> Path:
    resolved_staging = staging_root.expanduser().resolve(strict=False)
    for protected in protected_roots:
        resolved_protected = protected.expanduser().resolve(strict=False)
        # Refuse if staging_root is inside a protected root OR contains a protected root.
        for child, parent in ((resolved_staging, resolved_protected), (resolved_protected, resolved_staging)):
            try:
                child.relative_to(parent)
            except ValueError:
                continue
            raise ReconstructionError(
                f"Staging root {resolved_staging} overlaps protected source archive {resolved_protected}; "
                "reconstruct into a dedicated empty staging workspace only."
            )
    return resolved_staging


def _ensure_within(candidate: Path, boundary: Path) -> Path:
    resolved = candidate.resolve(strict=False)
    resolved_boundary = boundary.resolve(strict=False)
    try:
        resolved.relative_to(resolved_boundary)
    except ValueError as exc:
        raise ReconstructionError(
            f"Provider output path escapes staging boundary ({resolved_boundary}): {candidate}"
        ) from exc
    return resolved


def _compare_output(
    path: Path,
    *,
    expected_sha256: str | None,
    expected_snapshot: dict[str, Any] | None = None,
) -> tuple[str, str | None]:
    """Compare one reconstructed artifact against its baseline identity."""
    actual_sha = sha256_file(path)
    if not expected_sha256:
        return "new_output", None
    if actual_sha == expected_sha256.lower():
        return "exact_match", None

    # Distinguish legitimate upstream changes from unreadable/corrupt output.
    suffix = path.suffix.lower()
    raw = path.read_bytes()
    if suffix == ".json":
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderSchemaError(f"Reconstructed JSON artifact {path.name} is unreadable: {exc}") from exc
        if expected_snapshot is not None and isinstance(parsed, dict):
            changed_keys = sorted(
                key
                for key in set(expected_snapshot) | set(parsed)
                if expected_snapshot.get(key) != parsed.get(key)
            )
            return "upstream_changed", f"JSON digest changed; differing top-level keys: {', '.join(changed_keys) or 'nested'}"
        return "upstream_changed", "Valid JSON payload with updated upstream digest"

    if suffix == ".png":
        if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ProviderSchemaError(f"Reconstructed PNG imagery {path.name} failed signature verification")
        return "upstream_changed", f"Valid PNG imagery ({len(raw)} bytes) with updated upstream digest"

    if suffix in {".tif", ".tiff"}:
        if not (raw.startswith(b"II*\x00") or raw.startswith(b"MM\x00*")):
            raise ProviderSchemaError(f"Reconstructed TIFF imagery {path.name} failed signature verification")
        return "upstream_changed", f"Valid TIFF imagery ({len(raw)} bytes) with updated upstream digest"

    return "upstream_changed", f"Output digest changed ({len(raw)} bytes)"


def _load_existing_idempotent_receipt(
    receipt_path: Path,
    target_dir: Path,
    *,
    expected_provider: str | None,
    expected_operation: str | None,
    expected_parameters: dict[str, Any],
) -> dict[str, Any] | None:
    if not receipt_path.is_file():
        return None
    try:
        existing = yaml.safe_load(receipt_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(existing, dict) or existing.get("record_type") != "reproducibility_receipt":
        return None
    if existing.get("reproducibility_status") not in {"verified_exact", "upstream_changed"}:
        return None
    if (
        existing.get("provider") != expected_provider
        or existing.get("operation") != expected_operation
        or existing.get("parameters") != expected_parameters
    ):
        return None
    outputs = existing.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        return None
    for output in outputs:
        if not isinstance(output, dict):
            return None
        rel = output.get("relative_path")
        expected_sha = output.get("sha256")
        if not isinstance(rel, str) or not isinstance(expected_sha, str):
            return None
        candidate = _ensure_within(target_dir / rel, target_dir)
        if not candidate.is_file() or sha256_file(candidate) != expected_sha:
            return None
    return existing


def reconstruct_stage(
    targets: list[ReconstructionTarget],
    *,
    staging_root: Path,
    protected_roots: list[Path] | tuple[Path, ...] = (),
    execute: bool = False,
    approve_live: bool = False,
    bounds: ExecutionBounds | None = None,
    providers: dict[str, AcquisitionProvider] | None = None,
    synthetic_mode: bool = False,
    now_factory: Callable[[], datetime] | None = None,
    monotonic_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run a bounded, non-destructive staged reconstruction pilot and return a verification report."""
    active_bounds = bounds or ExecutionBounds()
    active_bounds.validate()
    resolved_staging = ensure_safe_staging_root(staging_root, protected_roots=protected_roots)

    if execute and not synthetic_mode and not approve_live:
        raise ReconstructionError(
            "Live provider reconstruction requires explicit operator approval (--execute --approve-live). "
            "Run dry-run first without --execute."
        )

    registry = providers if providers is not None else provider_registry()
    clock = now_factory or (lambda: datetime.now(timezone.utc))
    mode = "dry_run" if not execute else ("synthetic_fixture" if synthetic_mode else "live_approved")

    started_at = monotonic_fn()
    receipts: list[dict[str, Any]] = []
    processed_reproducible = 0
    total_bytes_written = 0
    live_calls_made = 0

    for target in targets:
        if not SAFE_ID_RE.fullmatch(target.record_id):
            raise ReconstructionError(f"Unsafe reconstruction record_id: {target.record_id!r}")

        item_start = monotonic_fn()
        attribution = default_attribution(target.provider, target.rights_and_attribution)
        base_provenance = {
            "job_id": target.job_id,
            "source_document_id": target.source_document_id,
            "source_uri": target.source_uri,
            "original_sha256": target.expected_sha256,
            "notes": list(target.notes),
        }

        if target.classification != "provider_reproducible":
            status = "unresolved" if target.classification == "unresolved" else "skipped_non_reproducible"
            receipts.append(
                {
                    "record_type": "reproducibility_receipt",
                    "receipt_version": "1",
                    "record_id": target.record_id,
                    "classification": target.classification,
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
            continue

        if processed_reproducible >= active_bounds.max_items:
            receipts.append(
                {
                    "record_type": "reproducibility_receipt",
                    "receipt_version": "1",
                    "record_id": target.record_id,
                    "classification": target.classification,
                    "reproducibility_status": "failed",
                    "provider": target.provider,
                    "provider_version": None,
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
            continue

        provider = registry.get(target.provider or "")
        if provider is None or not target.operation or target.operation not in provider.supported_operations:
            receipts.append(
                {
                    "record_type": "reproducibility_receipt",
                    "receipt_version": "1",
                    "record_id": target.record_id,
                    "classification": "unresolved",
                    "reproducibility_status": "unresolved",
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
                    "error": f"provider/operation unavailable: {target.provider}.{target.operation}",
                    "limitations": list(REPRODUCIBLE_LIMITATIONS),
                }
            )
            continue

        processed_reproducible += 1

        if not execute:
            receipts.append(
                {
                    "record_type": "reproducibility_receipt",
                    "receipt_version": "1",
                    "record_id": target.record_id,
                    "classification": target.classification,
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
            continue

        # Check wall-clock time budget before dispatching provider execution.
        if (monotonic_fn() - started_at) > active_bounds.max_seconds:
            receipts.append(
                {
                    "record_type": "reproducibility_receipt",
                    "receipt_version": "1",
                    "record_id": target.record_id,
                    "classification": target.classification,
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
            continue

        target_dir = _ensure_within(resolved_staging / "work" / target.record_id, resolved_staging)
        receipts_dir = _ensure_within(resolved_staging / "receipts", resolved_staging)
        receipt_path = _ensure_within(receipts_dir / f"{target.record_id}.yml", receipts_dir)

        # Idempotency: reuse verified staged outputs if already present and matching receipt.
        existing_receipt = _load_existing_idempotent_receipt(
            receipt_path,
            target_dir,
            expected_provider=provider.name,
            expected_operation=target.operation,
            expected_parameters=dict(target.parameters),
        )
        if existing_receipt is not None:
            reused = dict(existing_receipt)
            reused_retrieval = dict(reused.get("retrieval") or {})
            reused_retrieval["idempotent_reuse"] = True
            reused["retrieval"] = reused_retrieval
            receipts.append(reused)
            continue

        if live_calls_made > 0 and active_bounds.min_interval_seconds > 0:
            sleep_fn(active_bounds.min_interval_seconds)

        target_dir.mkdir(parents=True, exist_ok=True)
        receipts_dir.mkdir(parents=True, exist_ok=True)

        request = AcquisitionRequest(
            job_id=target.job_id or target.record_id,
            provider=provider.name,
            operation=target.operation,
            parameters=dict(target.parameters),
            archive_root=target_dir,
            dry_run=False,
            aoi=target.aoi,
        )
        try:
            result = provider.execute(request)
            live_calls_made += 1
            if result.status not in {"completed", "partial"}:
                raise ProviderError(f"provider returned non-completed status: {result.status} ({result.message})")

            outputs: list[dict[str, Any]] = []
            target_bytes = 0
            any_changed = False
            for artifact in result.artifacts:
                safe_artifact = _ensure_within(Path(artifact), target_dir)
                if not safe_artifact.is_file():
                    raise ProviderError(f"provider reported non-file artifact: {artifact}")
                size = safe_artifact.stat().st_size
                target_bytes += size
                if total_bytes_written + target_bytes > active_bounds.max_bytes:
                    raise ProviderError(
                        f"byte limit exceeded (max_bytes={active_bounds.max_bytes})"
                    )
                comparison, diff_summary = _compare_output(
                    safe_artifact,
                    expected_sha256=target.expected_sha256,
                    expected_snapshot=target.expected_snapshot,
                )
                if comparison == "upstream_changed":
                    any_changed = True
                media_type = mimetypes.guess_type(safe_artifact.name)[0] or "application/octet-stream"
                outputs.append(
                    {
                        "relative_path": safe_artifact.relative_to(target_dir).as_posix(),
                        "sha256": sha256_file(safe_artifact),
                        "size_bytes": size,
                        "media_type": media_type,
                        "comparison_status": comparison,
                        "expected_sha256": target.expected_sha256,
                        "diff_summary": diff_summary,
                    }
                )
            if not outputs:
                raise ProviderError("provider completed without producing any artifacts")
            total_bytes_written += target_bytes
            repro_status = "upstream_changed" if any_changed else "verified_exact"
            receipt = {
                "record_type": "reproducibility_receipt",
                "receipt_version": "1",
                "record_id": target.record_id,
                "classification": target.classification,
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
            receipt_path.write_text(
                yaml.safe_dump(receipt, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
            receipts.append(receipt)
        except (ProviderError, ReconstructionError, OSError) as exc:
            receipt = {
                "record_type": "reproducibility_receipt",
                "receipt_version": "1",
                "record_id": target.record_id,
                "classification": target.classification,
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
            receipt_path.write_text(
                yaml.safe_dump(receipt, sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
            receipts.append(receipt)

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
        help="Dedicated empty output directory for staged reconstruction (must not overlap existing archives).",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Execute reconstruction into --staging-root (defaults to dry-run).",
    )
    parser.add_argument(
        "--approve-live",
        action="store_true",
        help="Explicit operator approval required for live upstream provider requests.",
    )
    parser.add_argument("--max-items", type=int, default=10)
    parser.add_argument("--max-bytes", type=int, default=25 * 1024 * 1024)
    parser.add_argument("--max-seconds", type=float, default=120.0)
    parser.add_argument("--min-interval-seconds", type=float, default=0.5)
    parser.add_argument("--report", type=Path, help="Optional YAML/JSON verification report path.")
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
    protected = [root / "archive", root / "sources"]
    targets = load_targets_from_jobs_dir(jobs_dir)
    bounds = ExecutionBounds(
        max_items=args.max_items,
        max_bytes=args.max_bytes,
        max_seconds=args.max_seconds,
        min_interval_seconds=args.min_interval_seconds,
    )
    try:
        report = reconstruct_stage(
            targets,
            staging_root=args.staging_root,
            protected_roots=protected,
            execute=args.execute,
            approve_live=args.approve_live,
            bounds=bounds,
        )
    except ReconstructionError as exc:
        print(f"Reconstruction error: {exc}", file=sys.stderr)
        return 1

    if args.report:
        report_path = args.report.expanduser().resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        if report_path.suffix.lower() == ".json":
            report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        else:
            report_path.write_text(yaml.safe_dump(report, sort_keys=False, allow_unicode=True), encoding="utf-8")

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
