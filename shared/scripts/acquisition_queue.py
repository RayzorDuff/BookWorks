#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
QUEUE_ROOT = ROOT / "research" / "acquisition-queue" / "jobs"
ARCHIVE_ROOT = ROOT / "archive" / "acquisitions"
ACQUISITION_WORKSPACE = "property-public-data"
CATALOG_ROOT = ROOT / "catalogs" / "source-documents"
AOI_ROOT = ROOT / "catalogs" / "areas-of-interest"
PROPERTY_CANDIDATE_ROOT = ROOT / "catalogs" / "property-candidates"
PROPERTY_OWNERSHIP_HISTORY_ROOT = ROOT / "catalogs" / "property-ownership-histories"
PROPERTY_INDEX_ROOT = ROOT / "catalogs" / "property-index"

sys.path.insert(0, str(ENGINE_ROOT / "shared"))
from providers import AcquisitionRequest, ProviderError, get_provider, provider_registry  # noqa: E402
from providers.spatial import geometry_bounds, geometry_sha256, validate_geojson_geometry  # noqa: E402
from property_discovery import (  # noqa: E402
    candidate_id_for, candidate_identity_keys, reconcile_property_candidates,
    ownership_history_id_for, ownership_history_identity_keys, reconcile_property_ownership_histories,
)
from scripts.asset_workspaces import asset_uri, load_asset_roots, parse_asset_uri  # noqa: E402

TERMINAL = {"completed", "awaiting_review", "partial"}
RUNNABLE = {"queued", "retryable", "paused"}
VALID_STATES = RUNNABLE | TERMINAL | {"running", "failed"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def slug(value: str) -> str:
    result = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return result or "job"


def dump(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def safe_relative(path: Path, root: Path) -> str:
    resolved = path.resolve()
    root_resolved = root.resolve()
    try:
        return resolved.relative_to(root_resolved).as_posix()
    except ValueError as exc:
        raise ValueError(f"Provider artifact escaped archive root: {path}") from exc


def checksum(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()




def acquisition_archive_root() -> Path:
    """Return the configured external root for provider-generated source payloads."""
    roots = load_asset_roots()
    root = roots.get(ACQUISITION_WORKSPACE)
    if root is None:
        raise ValueError(
            "Live acquisition requires asset_roots.property-public-data in .bookworks.local.yml; "
            "provider source bytes must remain outside Git"
        )
    target = root / "acquisitions"
    target.mkdir(parents=True, exist_ok=True)
    return target


def external_artifact_record(artifact: Path, archive_root: Path) -> dict[str, Any]:
    resolved = artifact.resolve(strict=True)
    external_root = archive_root.resolve(strict=False)
    try:
        relative = resolved.relative_to(external_root)
    except ValueError as exc:
        raise ValueError(f"Provider artifact escaped external acquisition root: {artifact}") from exc
    return {
        "uri": asset_uri(ACQUISITION_WORKSPACE, f"acquisitions/{relative.as_posix()}"),
        "size_bytes": artifact.stat().st_size,
        "sha256": checksum(artifact),
        "original_filename": artifact.name,
        "media_type": "application/octet-stream",
        "format": artifact.suffix.lstrip(".").lower() or "unknown",
    }

def create_source_record(job: dict[str, Any], artifact: Path) -> str:
    rel = safe_relative(artifact, ROOT)
    source_id = f"source-acquisition-{job['id']}-{slug(artifact.stem)}"
    target = CATALOG_ROOT / f"{source_id}.yml"
    if target.exists():
        return source_id
    record = {
        "id": source_id,
        "record_type": "source_document",
        "title": artifact.name,
        "status": "draft",
        "confidence": "low",
        "summary": f"Source acquired by provider {job['provider']} for acquisition job {job['id']}.",
        "source": {
            "path": rel,
            "original_filename": artifact.name,
            "media_type": "application/octet-stream",
            "format": artifact.suffix.lstrip(".").lower() or "unknown",
            "size_bytes": artifact.stat().st_size,
            "sha256": checksum(artifact),
        },
        "facts": {
            "document_type": "unknown",
            "document_date": None,
            "received_date": None,
            "acquired_date": datetime.now(timezone.utc).date().isoformat(),
            "filing_date": None,
            "execution_date": None,
            "effective_date": None,
            "hearing_date": None,
            "service_date": None,
            "publication_date": None,
            "creator_entity_ids": [], "sender_entity_ids": [], "recipient_entity_ids": [],
            "issuing_body_entity_ids": [], "publication_ids": job.get("publication_ids", []),
            "related_document_ids": [],
        },
        "privacy": {"sensitivity": "ordinary", "notes": []},
        "provenance": {
            "intake_method": "acquisition_queue.py",
            "intake_date": datetime.now(timezone.utc).date().isoformat(),
            "acquired_from": job["provider"],
            "notes": [f"Acquisition job: {job['id']}", "Acquired content requires extraction and review."],
        },
        "extraction": {
            "status": "source_collected", "method": "not_started", "extracted_by": None,
            "extracted_date": None, "verified_by": None, "verified_date": None,
            "source_paths": [rel], "limitations": ["Provider acquisition does not verify catalog facts."],
        },
        "open_questions": [], "review_notes": [],
    }
    CATALOG_ROOT.mkdir(parents=True, exist_ok=True)
    target.write_text(dump(record), encoding="utf-8")
    return source_id


def create_external_source_record(job: dict[str, Any], artifact: dict[str, Any]) -> str:
    """Register a provider-acquired external source without copying bulky bytes into Git."""
    uri = str(artifact.get("uri") or "").strip()
    reference = parse_asset_uri(uri)
    original_filename = str(artifact.get("original_filename") or Path(reference.relative_path.name).name).strip()
    sha256 = str(artifact.get("sha256") or "").strip().lower()
    size_bytes = artifact.get("size_bytes")
    if not re.fullmatch(r"[a-f0-9]{64}", sha256):
        raise ValueError(f"External acquisition artifact has invalid sha256: {sha256!r}")
    if not isinstance(size_bytes, int) or size_bytes < 0:
        raise ValueError("External acquisition artifact requires non-negative integer size_bytes")
    source_id = f"source-external-{slug(job['provider'])}-{slug(Path(original_filename).stem)}-{sha256[:12]}"
    target = CATALOG_ROOT / f"{source_id}.yml"
    if target.exists():
        existing = load(target)
        asset = existing.get("asset") or {}
        if asset.get("uri") != uri or asset.get("sha256") != sha256 or asset.get("size_bytes") != size_bytes:
            raise ValueError(f"External source record conflict for {source_id}")
        return source_id
    media_type = str(artifact.get("media_type") or "application/octet-stream")
    fmt = artifact.get("format")
    record = {
        "id": source_id,
        "record_type": "source_document",
        "title": str(artifact.get("title") or original_filename),
        "status": "draft",
        "confidence": "low",
        "summary": str(artifact.get("summary") or f"External source acquired by provider {job['provider']}."),
        "asset": {
            "uri": uri,
            "original_filename": original_filename,
            "media_type": media_type,
            "format": fmt if fmt is not None else (Path(original_filename).suffix.lstrip(".").lower() or "unknown"),
            "size_bytes": size_bytes,
            "sha256": sha256,
        },
        "facts": {
            "document_type": "dataset",
            "document_date": None,
            "received_date": None,
            "acquired_date": datetime.now(timezone.utc).date().isoformat(),
            "filing_date": None,
            "execution_date": None,
            "effective_date": None,
            "hearing_date": None,
            "service_date": None,
            "publication_date": None,
            "creator_entity_ids": [], "sender_entity_ids": [], "recipient_entity_ids": [],
            "issuing_body_entity_ids": [], "publication_ids": job.get("publication_ids", []),
            "related_document_ids": [],
        },
        "privacy": {"sensitivity": "ordinary", "notes": []},
        "provenance": {
            "intake_method": "acquisition_queue.py",
            "intake_date": datetime.now(timezone.utc).date().isoformat(),
            "acquired_from": job["provider"],
            "notes": [
                "Bulky provider dataset retained in an external BookWorks asset workspace rather than Git.",
                "Acquired content requires extraction and review.",
            ],
        },
        "extraction": {
            "status": "source_collected", "method": "not_started", "extracted_by": None,
            "extracted_date": None, "verified_by": None, "verified_date": None,
            "source_paths": [uri], "limitations": ["Provider acquisition does not verify catalog facts."],
        },
        "open_questions": [], "review_notes": [],
    }
    CATALOG_ROOT.mkdir(parents=True, exist_ok=True)
    target.write_text(dump(record), encoding="utf-8")
    return source_id



def load_aoi(aoi_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,127}", aoi_id):
        raise ValueError(f"Invalid AOI ID: {aoi_id}")
    path = AOI_ROOT / f"{aoi_id}.yml"
    if not path.exists():
        raise ValueError(f"Unknown AOI: {aoi_id}")
    data = load(path)
    if data.get("record_type") != "area_of_interest":
        raise ValueError(f"AOI record has wrong record_type: {aoi_id}")
    validate_geojson_geometry(data.get("geometry"))
    return data


def create_or_update_aoi_record(job: dict[str, Any], candidate: dict[str, Any]) -> str:
    aoi_id = str(candidate.get("id") or "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,127}", aoi_id):
        raise ValueError(f"Provider returned invalid AOI ID: {aoi_id!r}")
    geometry = validate_geojson_geometry(candidate.get("geometry"))
    digest = geometry_sha256(geometry)
    if candidate.get("geometry_sha256") and candidate.get("geometry_sha256") != digest:
        raise ValueError(f"Provider AOI checksum mismatch for {aoi_id}")
    acquired_at = now()
    record = {
        "id": aoi_id,
        "record_type": "area_of_interest",
        "title": str(candidate.get("title") or aoi_id),
        "status": "draft",
        "confidence": "high",
        "summary": candidate.get("summary") or f"Spatial source geometry acquired by {job['provider']}.",
        "geometry": geometry,
        "crs": candidate.get("crs") or {"wkid": 4326, "name": "WGS 84"},
        "bounds": list(geometry_bounds(geometry)),
        "provenance": {
            "provider": job["provider"],
            "provider_version": job.get("provider_version"),
            "acquisition_job_id": job["id"],
            "acquired_at": acquired_at,
            "source_url": candidate.get("source_url"),
            "source_layer": candidate.get("source_layer"),
            "source_feature_id": candidate.get("source_feature_id"),
            "geometry_sha256": digest,
            "parent_aoi_ids": candidate.get("parent_aoi_ids") or [],
            "derivation": candidate.get("derivation"),
        },
        "publication_ids": job.get("publication_ids", []),
        "review_notes": ["Provider-acquired geometry remains draft until reviewed."],
    }
    AOI_ROOT.mkdir(parents=True, exist_ok=True)
    target = AOI_ROOT / f"{aoi_id}.yml"
    if target.exists():
        existing = load(target)
        existing_digest = ((existing.get("provenance") or {}).get("geometry_sha256"))
        if existing_digest == digest:
            return aoi_id
        raise ValueError(
            f"AOI {aoi_id} already exists with different geometry; use a new AOI ID or supersession workflow"
        )
    target.write_text(dump(record), encoding="utf-8")
    return aoi_id



def create_or_reconcile_property_candidate(job: dict[str, Any], candidate: dict[str, Any], source_ids: list[str]) -> str:
    """Persist one provider-normalized property candidate behind the review gate."""
    if not source_ids:
        raise ValueError("property candidate requires at least one archived source document")
    source_index = int(candidate.get("source_artifact_index", 0))
    if source_index < 0 or source_index >= len(source_ids):
        raise ValueError(f"property candidate source_artifact_index out of range: {source_index}")

    jurisdiction = candidate.get("jurisdiction") or {}
    identifiers = candidate.get("identifiers") or {}
    ownership = candidate.get("ownership") or {}
    normalized = {
        "id": "pending",
        "record_type": "property_candidate",
        "title": str(candidate.get("title") or identifiers.get("parcel_number") or identifiers.get("account_number") or "Discovered property candidate"),
        "status": "draft",
        "confidence": "low",
        "summary": str(candidate.get("summary") or "Owner-search result requiring review before publication selection."),
        "sources": [{"source_document_id": source_ids[source_index]}],
        "jurisdiction": {"state": str(jurisdiction.get("state") or "").upper(), "county": str(jurisdiction.get("county") or "")},
        "ownership": {
            "observed_names": list(ownership.get("observed_names") or []),
            "match_status": "unreviewed",
            "matches": list(ownership.get("matches") or []),
        },
        "identifiers": {
            "parcel_number": identifiers.get("parcel_number"),
            "account_number": identifiers.get("account_number"),
            "schedule_number": identifiers.get("schedule_number"),
            "source_record_identifier": identifiers.get("source_record_identifier"),
        },
        "property": dict(candidate.get("property") or {}),
        "classification": dict(candidate.get("classification") or {"dryland_farm_status": "unknown", "rental_status": "unknown"}),
        "review": {"state": "discovered", "reviewer": None, "reviewed_at": None, "reason": None, "selected_publications": []},
        "provenance": {
            "observations": [{
                "source_provider": job["provider"],
                "acquisition_job_id": job["id"],
                "source_document_id": source_ids[source_index],
                "source_record_identifier": identifiers.get("source_record_identifier") or identifiers.get("account_number") or identifiers.get("parcel_number"),
                "acquired_at": now(),
            }]
        },
        "reconciliation": {"conflicts": [], "notes": []},
        "open_questions": list(candidate.get("open_questions") or []),
        "review_notes": list(candidate.get("review_notes") or []),
    }
    normalized["id"] = candidate_id_for(normalized)
    PROPERTY_CANDIDATE_ROOT.mkdir(parents=True, exist_ok=True)
    incoming_keys = set(candidate_identity_keys(normalized))
    matches: list[Path] = []
    for path in sorted(PROPERTY_CANDIDATE_ROOT.glob("*.yml")):
        existing = load(path)
        if existing.get("record_type") != "property_candidate":
            continue
        if incoming_keys & set(candidate_identity_keys(existing)):
            matches.append(path)
    if len(matches) > 1:
        raise ValueError("property candidate overlaps multiple existing inventory records")
    if matches:
        target = matches[0]
        merged = reconcile_property_candidates(load(target), normalized)
        merged["id"] = target.stem
        target.write_text(dump(merged), encoding="utf-8")
        return target.stem
    target = PROPERTY_CANDIDATE_ROOT / f"{normalized['id']}.yml"
    if target.exists():
        raise ValueError(f"refusing to replace existing non-matching property candidate: {target}")
    target.write_text(dump(normalized), encoding="utf-8")
    return normalized["id"]


def _norm_property_identifier(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


def resolve_property_index_id(jurisdiction: dict[str, Any], identifiers: dict[str, Any]) -> str | None:
    state = str(jurisdiction.get("state") or "").upper()
    county = str(jurisdiction.get("county") or "").strip().casefold()
    wanted = {key: _norm_property_identifier(identifiers.get(key)) for key in ("parcel_number", "account_number", "schedule_number") if identifiers.get(key)}
    matches: list[str] = []
    for path in sorted(PROPERTY_INDEX_ROOT.glob("*.yml")):
        record = load(path)
        facts = record.get("facts") or {}
        if str(facts.get("state") or "").upper() != state or str(facts.get("county") or "").strip().casefold() != county:
            continue
        if any(_norm_property_identifier(facts.get(key)) == value for key, value in wanted.items() if facts.get(key)):
            matches.append(str(record.get("id") or path.stem))
    if len(matches) > 1:
        raise ValueError(f"historical ownership observation matches multiple canonical property records: {matches}")
    return matches[0] if matches else None


def _evidence_for_source(source_ids: list[str], source_index: int) -> list[dict[str, str]]:
    if source_index < 0 or source_index >= len(source_ids):
        raise ValueError(f"property ownership history source_artifact_index out of range: {source_index}")
    return [{"source_document_id": source_ids[source_index]}]


def create_or_reconcile_property_ownership_history(job: dict[str, Any], history: dict[str, Any], source_ids: list[str]) -> str:
    if not source_ids:
        raise ValueError("property ownership history requires at least one archived source document")
    source_index = int(history.get("source_artifact_index", 0))
    evidence = _evidence_for_source(source_ids, source_index)
    jurisdiction = dict(history.get("jurisdiction") or {})
    property_data = dict(history.get("property") or {})
    identifiers = dict(property_data.get("identifiers") or {})
    property_index_id = property_data.get("property_index_id") or resolve_property_index_id(jurisdiction, identifiers)
    intervals = []
    for interval in history.get("intervals") or []:
        row = dict(interval)
        row.pop("source_artifact_index", None)
        row["evidence"] = row.get("evidence") or evidence
        intervals.append(row)
    events = []
    for event in history.get("events") or []:
        row = dict(event)
        row.pop("source_artifact_index", None)
        row["evidence"] = row.get("evidence") or evidence
        events.append(row)
    normalized = {
        "id": "pending",
        "record_type": "property_ownership_history",
        "title": str(history.get("title") or property_data.get("property_address") or identifiers.get("parcel_number") or "Historical property ownership"),
        "status": "draft",
        "confidence": str(history.get("confidence") or "low"),
        "summary": str(history.get("summary") or "Historical owner-search evidence requiring review."),
        "jurisdiction": {"state": str(jurisdiction.get("state") or "").upper(), "county": str(jurisdiction.get("county") or "")},
        "property": {
            "property_index_id": property_index_id,
            "candidate_id": property_data.get("candidate_id"),
            "property_address": property_data.get("property_address"),
            "identifiers": {key: identifiers.get(key) for key in ("parcel_number", "account_number", "schedule_number", "source_record_identifier")},
        },
        "owners": list(history.get("owners") or []),
        "intervals": intervals,
        "events": events,
        "sources": evidence,
        "extraction": {
            "status": "source_collected",
            "method": "provider_history_observation",
            "extracted_by": None,
            "extracted_date": None,
            "verified_by": None,
            "verified_date": None,
            "source_paths": [],
            "limitations": ["Provider-produced ownership history requires review before publication use."],
        },
        "review": {"state": "discovered", "reviewer": None, "reviewed_at": None, "reason": None},
        "provenance": {"observations": [{
            "source_provider": job["provider"], "acquisition_job_id": job["id"],
            "source_document_id": source_ids[source_index], "acquired_at": now(),
        }]},
        "reconciliation": {"conflicts": [], "notes": []},
        "open_questions": list(history.get("open_questions") or []),
        "review_notes": list(history.get("review_notes") or []),
    }
    normalized["id"] = ownership_history_id_for(normalized)
    PROPERTY_OWNERSHIP_HISTORY_ROOT.mkdir(parents=True, exist_ok=True)
    incoming_keys = set(ownership_history_identity_keys(normalized))
    matches = []
    for path in sorted(PROPERTY_OWNERSHIP_HISTORY_ROOT.glob("*.yml")):
        existing = load(path)
        if existing.get("record_type") == "property_ownership_history" and incoming_keys & set(ownership_history_identity_keys(existing)):
            matches.append(path)
    if len(matches) > 1:
        raise ValueError("property ownership history overlaps multiple existing records")
    if matches:
        target = matches[0]
        merged = reconcile_property_ownership_histories(load(target), normalized)
        merged["id"] = target.stem
        target.write_text(dump(merged), encoding="utf-8")
        return target.stem
    target = PROPERTY_OWNERSHIP_HISTORY_ROOT / f"{normalized['id']}.yml"
    target.write_text(dump(normalized), encoding="utf-8")
    return normalized["id"]

def enqueue(args: argparse.Namespace) -> int:
    provider = get_provider(args.provider)
    if args.operation not in provider.supported_operations:
        print(f"Provider '{args.provider}' does not support '{args.operation}'", file=sys.stderr)
        return 2
    parameters = yaml.safe_load(args.parameters) if args.parameters else {}
    if not isinstance(parameters, dict):
        print("--parameters must be a YAML/JSON mapping", file=sys.stderr)
        return 2
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fingerprint = hashlib.sha256(dump(parameters).encode()).hexdigest()[:8]
    job_id = args.id or f"acq-{stamp}-{slug(args.provider)}-{slug(args.operation)}-{fingerprint}"
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,127}", job_id):
        print("Job ID must use lowercase letters, numbers, and hyphens", file=sys.stderr)
        return 2
    path = QUEUE_ROOT / f"{job_id}.yml"
    if path.exists():
        print(f"Job already exists: {path.relative_to(ROOT)}", file=sys.stderr)
        return 3
    job = {
        "id": job_id, "record_type": "acquisition_job", "provider": args.provider,
        "provider_version": provider.version, "operation": args.operation,
        "status": "queued", "parameters": parameters, "publication_ids": args.publication,
        "created_at": now(), "updated_at": now(), "started_at": None, "completed_at": None,
        "attempts": 0, "max_attempts": args.max_attempts, "dry_run": args.dry_run,
        "artifacts": [], "source_document_ids": [], "area_of_interest_ids": [], "property_candidate_ids": [], "property_ownership_history_ids": [], "result_metadata": {},
        "last_message": None, "last_error": None, "audit": [{"at": now(), "event": "enqueued"}],
    }
    QUEUE_ROOT.mkdir(parents=True, exist_ok=True)
    path.write_text(dump(job), encoding="utf-8")
    print(f"Enqueued {job_id}")
    return 0


def run_job(path: Path, force_dry_run: bool = False) -> int:
    job = load(path)
    if job.get("status") not in RUNNABLE:
        print(f"Skipping {job.get('id')}: status is {job.get('status')}")
        return 0
    provider = get_provider(str(job["provider"]))
    if force_dry_run:
        # A command-line dry run is an inspection of the queued operation, not
        # an execution-state transition. Keep the durable job byte-for-byte
        # unchanged so the same queued job can be run authoritatively afterward.
        parameters = job.get("parameters", {})
        try:
            aoi = None
            if isinstance(parameters, dict) and parameters.get("aoi_id"):
                aoi = load_aoi(str(parameters["aoi_id"]))
            request = AcquisitionRequest(
                job_id=job["id"], provider=job["provider"], operation=job["operation"],
                parameters=parameters, archive_root=ARCHIVE_ROOT, dry_run=True, aoi=aoi,
            )
            result = provider.execute(request)
            if result.status not in VALID_STATES:
                raise ProviderError(f"Provider returned invalid status '{result.status}'")
            print(f"{job['id']}: dry-run - {result.message}")
            return 0
        except Exception as exc:
            print(f"{job['id']}: dry-run failed - {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
    job["status"] = "running"; job["started_at"] = now(); job["updated_at"] = now()
    job["provider_version"] = str(provider.version)
    job["attempts"] = int(job.get("attempts", 0)) + 1
    job.setdefault("audit", []).append({"at": now(), "event": "started", "attempt": job["attempts"]})
    path.write_text(dump(job), encoding="utf-8")
    parameters = job.get("parameters", {})
    try:
        aoi = None
        if isinstance(parameters, dict) and parameters.get("aoi_id"):
            aoi = load_aoi(str(parameters["aoi_id"]))
        archive_root = ARCHIVE_ROOT if bool(job.get("dry_run")) else acquisition_archive_root()
        request = AcquisitionRequest(
            job_id=job["id"], provider=job["provider"], operation=job["operation"],
            parameters=parameters, archive_root=archive_root,
            dry_run=bool(job.get("dry_run")) or force_dry_run, aoi=aoi,
        )
        result = provider.execute(request)
        if result.status not in VALID_STATES:
            raise ProviderError(f"Provider returned invalid status '{result.status}'")
        artifacts = []
        source_ids = []
        for artifact in result.artifacts:
            if request.dry_run:
                rel = safe_relative(artifact, ROOT)
                artifacts.append({"path": rel, "size_bytes": artifact.stat().st_size, "sha256": checksum(artifact)})
                continue
            external_artifact = external_artifact_record(artifact, archive_root)
            artifacts.append({
                "uri": external_artifact["uri"],
                "size_bytes": external_artifact["size_bytes"],
                "sha256": external_artifact["sha256"],
            })
            source_ids.append(create_external_source_record(job, external_artifact))
        if not request.dry_run:
            for external_artifact in result.external_artifacts:
                source_ids.append(create_external_source_record(job, external_artifact))
        job["status"] = result.status; job["last_message"] = result.message
        aoi_ids = []
        if not request.dry_run:
            for candidate in result.aois:
                aoi_ids.append(create_or_update_aoi_record(job, candidate))
        property_candidate_ids = []
        if not request.dry_run:
            for candidate in result.property_candidates:
                candidate_id = create_or_reconcile_property_candidate(job, candidate, source_ids)
                if candidate_id not in property_candidate_ids:
                    property_candidate_ids.append(candidate_id)
        property_ownership_history_ids = []
        if not request.dry_run:
            for history in result.property_ownership_histories:
                history_id = create_or_reconcile_property_ownership_history(job, history, source_ids)
                if history_id not in property_ownership_history_ids:
                    property_ownership_history_ids.append(history_id)
        job["result_metadata"] = result.metadata; job["artifacts"] = artifacts
        job["source_document_ids"] = source_ids; job["area_of_interest_ids"] = aoi_ids; job["property_candidate_ids"] = property_candidate_ids; job["property_ownership_history_ids"] = property_ownership_history_ids; job["last_error"] = None
        if result.status in TERMINAL:
            job["completed_at"] = now()
        job["audit"].append({"at": now(), "event": "finished", "status": result.status})
    except Exception as exc:
        retryable = isinstance(exc, ProviderError) and getattr(exc, "retryable", False)
        attempts = int(job.get("attempts", 0)); max_attempts = int(job.get("max_attempts", 3))
        job["status"] = "retryable" if retryable and attempts < max_attempts else "failed"
        job["last_error"] = f"{type(exc).__name__}: {exc}"
        job["audit"].append({"at": now(), "event": "failed", "error": job["last_error"]})
    job["updated_at"] = now(); path.write_text(dump(job), encoding="utf-8")
    print(f"{job['id']}: {job['status']} - {job.get('last_message') or job.get('last_error')}")
    return 0 if job["status"] not in {"failed"} else 1


def run(args: argparse.Namespace) -> int:
    if args.id:
        path = QUEUE_ROOT / f"{args.id}.yml"
        if not path.exists():
            print(f"Unknown acquisition job: {args.id}", file=sys.stderr); return 2
        return run_job(path, args.dry_run)
    rc = 0
    for path in sorted(QUEUE_ROOT.glob("*.yml")):
        rc = max(rc, run_job(path, args.dry_run))
    return rc


def set_status(args: argparse.Namespace, status: str) -> int:
    path = QUEUE_ROOT / f"{args.id}.yml"
    if not path.exists():
        print(f"Unknown acquisition job: {args.id}", file=sys.stderr); return 2
    job = load(path); job["status"] = status; job["updated_at"] = now()
    audit_event = {"at": now(), "event": status}
    if status == "retryable":
        attempts = int(job.get("attempts", 0))
        previous_max_attempts = int(job.get("max_attempts", 3))
        next_max_attempts = max(previous_max_attempts, attempts + 3)
        job["max_attempts"] = next_max_attempts
        job["last_error"] = None
        job.pop("completed_at", None)
        audit_event.update({
            "attempts_before_retry": attempts,
            "previous_max_attempts": previous_max_attempts,
            "max_attempts_after_retry": next_max_attempts,
        })
    job.setdefault("audit", []).append(audit_event)
    path.write_text(dump(job), encoding="utf-8")
    print(f"{args.id}: {status}"); return 0


def list_jobs(_: argparse.Namespace) -> int:
    for path in sorted(QUEUE_ROOT.glob("*.yml")):
        job = load(path)
        print(f"{job.get('id')}\t{job.get('status')}\t{job.get('provider')}\t{job.get('operation')}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Durable BookWorks acquisition queue")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("enqueue"); p.add_argument("--provider", required=True)
    p.add_argument("--operation", required=True); p.add_argument("--parameters", default="{}")
    p.add_argument("--publication", action="append", default=[]); p.add_argument("--id")
    p.add_argument("--max-attempts", type=int, default=3); p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("run"); p.add_argument("--id"); p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("retry"); p.add_argument("--id", required=True)
    p = sub.add_parser("resume"); p.add_argument("--id", required=True)
    sub.add_parser("list"); sub.add_parser("providers")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.command == "enqueue": return enqueue(args)
    if args.command == "run": return run(args)
    if args.command == "retry": return set_status(args, "retryable")
    if args.command == "resume": return set_status(args, "queued")
    if args.command == "list": return list_jobs(args)
    if args.command == "providers":
        for name, provider in sorted(provider_registry().items()):
            print(f"{name}\tv{provider.version}\t{','.join(provider.supported_operations)}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
