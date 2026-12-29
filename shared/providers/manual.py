#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import re
import yaml

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError


class ManualAcquisitionProvider(AcquisitionProvider):
    name = "manual"
    version = "2"
    supported_operations = (
        "search_owner", "search_property_owner", "search_property_owner_history", "search_parcel", "search_zoning", "search_identifier", "search_well_permit", "search_wdid", "download_document",
        "download_report", "download_map", "extract_acquisition_metadata",
        "query_geometry", "query_bbox", "query_point", "query_radius", "describe_layer",
        "download_features", "download_dataset", "download_raster",
    )

    @staticmethod
    def _load_mapping(path: Path) -> dict[str, Any]:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ProviderError(f"Manual review worksheet must contain a YAML mapping: {path}")
        return data

    @staticmethod
    def _safe_job_file(job_dir: Path, value: str) -> Path:
        rel = Path(str(value or "").strip())
        if not rel.as_posix() or rel.is_absolute() or ".." in rel.parts:
            raise ProviderError(f"Manual review evidence_file must be a relative path inside {job_dir.name}: {value!r}")
        path = (job_dir / rel).resolve()
        try:
            path.relative_to(job_dir.resolve())
        except ValueError as exc:
            raise ProviderError(f"Manual review evidence_file escapes the job archive: {value!r}") from exc
        if not path.is_file():
            raise ProviderError(f"Manual review evidence file does not exist: {path}")
        return path

    def _property_owner_review(self, request: AcquisitionRequest) -> AcquisitionResult:
        rel = Path(self.name) / request.job_id / "manual-review.yml"
        target = request.archive_root / rel
        job_dir = target.parent
        params = request.parameters

        if request.dry_run:
            return AcquisitionResult(
                "awaiting_review",
                f"Would create structured property-owner review {rel}",
                metadata={"planned_path": str(rel)},
            )

        if not target.exists():
            payload = {
                "record_type": "manual_property_owner_review",
                "job_id": request.job_id,
                "provider": self.name,
                "operation": request.operation,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "parameters": params,
                "status": "awaiting_review",
                "review": {
                    "reviewer": None,
                    "reviewed_at": None,
                    "outcome": "pending",
                    "source_url": params.get("parcel_search_url"),
                    "searched_variants": list(params.get("search_variants") or [params.get("owner_name")]),
                    "notes": [],
                },
                "evidence_files": [],
                "results": [],
                "instructions": [
                    "Search only the authoritative county owner/parcel system named in parameters.",
                    "Search every configured owner-name variant and record positive or reviewed-negative results.",
                    "Save at least one authoritative result page, print/PDF, screenshot, or exported HTML in this job directory.",
                    "Set status to completed and review.outcome to matches_found or no_matches.",
                    "For matches_found, add one results entry per distinct parcel and identify its evidence_file.",
                    "Do not infer historical ownership from a current-owner search result.",
                ],
                "result_template": {
                    "observed_names": ["OWNER NAME AS DISPLAYED"],
                    "parcel_number": None,
                    "account_number": None,
                    "schedule_number": None,
                    "source_record_identifier": None,
                    "property_address": None,
                    "assessor_value": None,
                    "evidence_file": "saved-result.pdf",
                    "notes": [],
                },
            }
            job_dir.mkdir(parents=True, exist_ok=True)
            target.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
            return AcquisitionResult(
                "awaiting_review",
                f"Structured property-owner review ready: {rel}",
                metadata={"review_path": str(rel)},
            )

        data = self._load_mapping(target)
        status = str(data.get("status") or "awaiting_review")
        review = data.get("review") or {}
        outcome = str(review.get("outcome") or "pending")
        if status != "completed":
            return AcquisitionResult(
                "awaiting_review",
                f"Manual property-owner review still pending: {rel}",
                metadata={"review_path": str(rel), "review_outcome": outcome},
            )

        if outcome not in {"matches_found", "no_matches"}:
            raise ProviderError("Completed property-owner review requires review.outcome=matches_found or no_matches")
        reviewer = str(review.get("reviewer") or "").strip()
        reviewed_at = str(review.get("reviewed_at") or "").strip()
        source_url = str(review.get("source_url") or params.get("parcel_search_url") or "").strip()
        searched_variants = [str(x).strip() for x in (review.get("searched_variants") or []) if str(x).strip()]
        if not reviewer or not reviewed_at or not source_url or not searched_variants:
            raise ProviderError("Completed property-owner review requires reviewer, reviewed_at, source_url, and searched_variants")

        evidence_names = [str(x).strip() for x in (data.get("evidence_files") or []) if str(x).strip()]
        results = data.get("results") or []
        if not isinstance(results, list):
            raise ProviderError("Manual property-owner results must be a list")
        for row in results:
            if isinstance(row, dict) and row.get("evidence_file"):
                evidence_names.append(str(row["evidence_file"]).strip())
        evidence_names = list(dict.fromkeys(x for x in evidence_names if x))
        if not evidence_names:
            raise ProviderError("Completed property-owner review requires at least one evidence_file")
        evidence_paths = [self._safe_job_file(job_dir, name) for name in evidence_names]
        evidence_index = {name: idx for idx, name in enumerate(evidence_names)}

        if outcome == "no_matches":
            if results:
                raise ProviderError("no_matches review must not contain results entries")
            return AcquisitionResult(
                "completed",
                f"Reviewed negative property-owner search for {params.get('county')}, {params.get('state')}",
                artifacts=evidence_paths,
                metadata={
                    "review_outcome": "no_matches",
                    "reviewer": reviewer,
                    "reviewed_at": reviewed_at,
                    "source_url": source_url,
                    "searched_variants": searched_variants,
                    "property_candidate_count": 0,
                },
            )

        if not results:
            raise ProviderError("matches_found review requires at least one results entry")

        owner_definition_id = str(params.get("owner_definition_id") or "").strip()
        owner_id = str(params.get("owner_id") or "").strip()
        canonical_name = str(params.get("canonical_owner_name") or params.get("owner_name") or "").strip()
        if not owner_definition_id or not owner_id or not canonical_name:
            raise ProviderError("Manual owner-search job is missing configured owner identity parameters")

        candidates = []
        for index, row in enumerate(results, start=1):
            if not isinstance(row, dict):
                raise ProviderError(f"Manual property-owner result #{index} must be a mapping")
            observed_names = [str(x).strip() for x in (row.get("observed_names") or []) if str(x).strip()]
            if not observed_names:
                raise ProviderError(f"Manual property-owner result #{index} requires observed_names")
            identifiers = {
                "parcel_number": row.get("parcel_number"),
                "account_number": row.get("account_number"),
                "schedule_number": row.get("schedule_number"),
                "source_record_identifier": row.get("source_record_identifier"),
            }
            if not any(str(v or "").strip() for v in identifiers.values()):
                raise ProviderError(f"Manual property-owner result #{index} requires a parcel/account/schedule/source identifier")
            evidence_name = str(row.get("evidence_file") or evidence_names[0]).strip()
            if evidence_name not in evidence_index:
                raise ProviderError(f"Manual property-owner result #{index} references undeclared evidence_file {evidence_name!r}")

            search_variant = str(row.get("matched_search_variant") or params.get("owner_name") or canonical_name).strip()
            if search_variant not in searched_variants:
                raise ProviderError(
                    f"Manual property-owner result #{index} matched_search_variant {search_variant!r} was not recorded in searched_variants"
                )
            property_data = {}
            if row.get("property_address") is not None:
                property_data["property_address"] = row.get("property_address")
            if row.get("assessor_value") is not None:
                property_data["assessor_value"] = row.get("assessor_value")

            candidates.append({
                "title": str(row.get("title") or row.get("property_address") or identifiers.get("parcel_number") or identifiers.get("account_number")),
                "summary": f"Manual authoritative owner-search result from {params.get('authority') or params.get('county') or 'county assessor'}.",
                "jurisdiction": {"state": str(params.get("state") or "").upper(), "county": str(params.get("county") or "")},
                "ownership": {
                    "observed_names": observed_names,
                    "matches": [{
                        "owner_definition_id": owner_definition_id,
                        "owner_id": owner_id,
                        "canonical_name": canonical_name,
                        "search_variant": search_variant,
                        "match_basis": "manual_review",
                        "notes": [f"Reviewed by {reviewer} on {reviewed_at} from {source_url}"],
                    }],
                },
                "identifiers": identifiers,
                "property": property_data,
                "classification": {"dryland_farm_status": "unknown", "rental_status": "unknown"},
                "source_artifact_index": evidence_index[evidence_name],
                "open_questions": [
                    "Enrich this parcel from an authoritative parcel-detail or statewide parcel source before classification or publication selection."
                ],
                "review_notes": list(row.get("notes") or []),
            })

        return AcquisitionResult(
            "completed",
            f"Imported {len(candidates)} reviewed property-owner result(s) for {params.get('county')}, {params.get('state')}",
            artifacts=evidence_paths,
            property_candidates=candidates,
            metadata={
                "review_outcome": "matches_found",
                "reviewer": reviewer,
                "reviewed_at": reviewed_at,
                "source_url": source_url,
                "searched_variants": searched_variants,
                "property_candidate_count": len(candidates),
            },
        )

    def _property_owner_history_review(self, request: AcquisitionRequest) -> AcquisitionResult:
        rel = Path(self.name) / request.job_id / "manual-review.yml"
        target = request.archive_root / rel
        job_dir = target.parent
        params = request.parameters

        if request.dry_run:
            return AcquisitionResult(
                "awaiting_review",
                f"Would create structured property-owner-history review {rel}",
                metadata={"planned_path": str(rel)},
            )

        if not target.exists():
            configured_owners = list(params.get("owners") or [])
            if not configured_owners and params.get("owner_id"):
                configured_owners = [{
                    "owner_definition_id": params.get("owner_definition_id"),
                    "owner_id": params.get("owner_id"),
                    "canonical_name": params.get("canonical_owner_name") or params.get("owner_name"),
                }]
            payload = {
                "record_type": "manual_property_owner_history_review",
                "job_id": request.job_id,
                "provider": self.name,
                "operation": request.operation,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "parameters": params,
                "status": "awaiting_review",
                "review": {
                    "reviewer": None,
                    "reviewed_at": None,
                    "outcome": "pending",
                    "source_url": params.get("history_search_url"),
                    "notes": [],
                },
                "evidence_files": [],
                "histories": [],
                "instructions": [
                    "Search only the authoritative recorder/Register of Deeds/title-history source identified for this job.",
                    "Preserve reviewed negative results; a current-assessor zero result is not historical evidence.",
                    "Save the authoritative search result, deed/index page, instrument, or equivalent evidence in this job directory.",
                    "For each property, record owners, a bounded/open ownership interval, and any supported transfer events.",
                    "Use null dates when the evidence does not establish a boundary; do not infer dates from current ownership alone.",
                    "Set status to completed and review.outcome to histories_found or no_history_matches.",
                ],
                "history_template": {
                    "title": None,
                    "property_address": None,
                    "parcel_number": None,
                    "account_number": None,
                    "schedule_number": None,
                    "source_record_identifier": None,
                    "owners": configured_owners,
                    "intervals": [{
                        "valid_from": None,
                        "valid_to": None,
                        "basis": "manual_reconciliation",
                        "confidence": "unknown",
                        "notes": [],
                    }],
                    "events": [],
                    "evidence_file": "saved-record.pdf",
                    "summary": None,
                    "open_questions": [],
                    "review_notes": [],
                },
            }
            job_dir.mkdir(parents=True, exist_ok=True)
            target.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
            return AcquisitionResult(
                "awaiting_review",
                f"Structured property-owner-history review ready: {rel}",
                metadata={"review_path": str(rel)},
            )

        data = self._load_mapping(target)
        status = str(data.get("status") or "awaiting_review")
        review = data.get("review") or {}
        outcome = str(review.get("outcome") or "pending")
        if status != "completed":
            return AcquisitionResult(
                "awaiting_review",
                f"Manual property-owner-history review still pending: {rel}",
                metadata={"review_path": str(rel), "review_outcome": outcome},
            )
        if outcome not in {"histories_found", "no_history_matches"}:
            raise ProviderError("Completed property-owner-history review requires review.outcome=histories_found or no_history_matches")
        reviewer = str(review.get("reviewer") or "").strip()
        reviewed_at = str(review.get("reviewed_at") or "").strip()
        source_url = str(review.get("source_url") or params.get("history_search_url") or "").strip()
        if not reviewer or not reviewed_at or not source_url:
            raise ProviderError("Completed property-owner-history review requires reviewer, reviewed_at, and source_url")

        evidence_names = [str(x).strip() for x in (data.get("evidence_files") or []) if str(x).strip()]
        histories = data.get("histories") or []
        if not isinstance(histories, list):
            raise ProviderError("Manual property-owner-history histories must be a list")
        for row in histories:
            if isinstance(row, dict) and row.get("evidence_file"):
                evidence_names.append(str(row["evidence_file"]).strip())
        evidence_names = list(dict.fromkeys(x for x in evidence_names if x))
        if not evidence_names:
            raise ProviderError("Completed property-owner-history review requires at least one evidence_file")
        evidence_paths = [self._safe_job_file(job_dir, name) for name in evidence_names]
        evidence_index = {name: idx for idx, name in enumerate(evidence_names)}

        if outcome == "no_history_matches":
            if histories:
                raise ProviderError("no_history_matches review must not contain histories entries")
            return AcquisitionResult(
                "completed",
                f"Reviewed negative historical property-owner search for {params.get('county')}, {params.get('state')}",
                artifacts=evidence_paths,
                metadata={
                    "review_outcome": "no_history_matches",
                    "reviewer": reviewer,
                    "reviewed_at": reviewed_at,
                    "source_url": source_url,
                    "property_ownership_history_count": 0,
                },
            )

        if not histories:
            raise ProviderError("histories_found review requires at least one histories entry")
        normalized_histories = []
        allowed_bases = {
            "recorded_acquisition_and_disposition", "recorded_acquisition_open_ended",
            "current_assessor_observation", "derived_between_transfers", "manual_reconciliation",
        }
        for index, row in enumerate(histories, start=1):
            if not isinstance(row, dict):
                raise ProviderError(f"Manual property-owner-history entry #{index} must be a mapping")
            identifiers = {
                "parcel_number": row.get("parcel_number"),
                "account_number": row.get("account_number"),
                "schedule_number": row.get("schedule_number"),
                "source_record_identifier": row.get("source_record_identifier"),
            }
            if not any(str(v or "").strip() for v in identifiers.values()):
                raise ProviderError(f"Manual property-owner-history entry #{index} requires a parcel/account/schedule/source identifier")
            owners = row.get("owners") or []
            if not isinstance(owners, list) or not owners:
                raise ProviderError(f"Manual property-owner-history entry #{index} requires owners")
            for owner in owners:
                if not isinstance(owner, dict) or not all(str(owner.get(k) or "").strip() for k in ("owner_definition_id", "owner_id", "canonical_name")):
                    raise ProviderError(f"Manual property-owner-history entry #{index} has an incomplete owner identity")
            intervals = row.get("intervals") or []
            if not isinstance(intervals, list) or not intervals:
                raise ProviderError(f"Manual property-owner-history entry #{index} requires at least one interval")
            for interval in intervals:
                if not isinstance(interval, dict) or str(interval.get("basis") or "") not in allowed_bases:
                    raise ProviderError(f"Manual property-owner-history entry #{index} has an invalid interval basis")
                if not str(interval.get("confidence") or "").strip():
                    raise ProviderError(f"Manual property-owner-history entry #{index} interval requires confidence")
                if str(interval.get("basis") or "") == "current_assessor_observation" and (interval.get("valid_from") or interval.get("valid_to")):
                    raise ProviderError(
                        f"Manual property-owner-history entry #{index} cannot turn a current assessor observation into a dated historical interval"
                    )
            evidence_name = str(row.get("evidence_file") or evidence_names[0]).strip()
            if evidence_name not in evidence_index:
                raise ProviderError(f"Manual property-owner-history entry #{index} references undeclared evidence_file {evidence_name!r}")
            source_index = evidence_index[evidence_name]
            normalized_histories.append({
                "title": row.get("title"),
                "summary": row.get("summary") or "Reviewed manual recorder/Register of Deeds ownership-history evidence.",
                "confidence": row.get("confidence") or "medium",
                "jurisdiction": {"state": str(params.get("state") or "").upper(), "county": str(params.get("county") or "")},
                "property": {"property_address": row.get("property_address"), "identifiers": identifiers},
                "owners": owners,
                "intervals": [dict(item, source_artifact_index=source_index) for item in intervals],
                "events": [dict(item, source_artifact_index=source_index) for item in (row.get("events") or [])],
                "source_artifact_index": source_index,
                "open_questions": list(row.get("open_questions") or []),
                "review_notes": [
                    f"Manual history review completed by {reviewer} at {reviewed_at}.",
                    *list(row.get("review_notes") or []),
                ],
            })
        return AcquisitionResult(
            "completed",
            f"Imported {len(normalized_histories)} reviewed property-owner history record(s) for {params.get('county')}, {params.get('state')}",
            artifacts=evidence_paths,
            property_ownership_histories=normalized_histories,
            metadata={
                "review_outcome": "histories_found",
                "reviewer": reviewer,
                "reviewed_at": reviewed_at,
                "source_url": source_url,
                "property_ownership_history_count": len(normalized_histories),
            },
        )

    def _worksheet(self, request: AcquisitionRequest) -> AcquisitionResult:
        if request.operation == "search_property_owner":
            return self._property_owner_review(request)
        if request.operation == "search_property_owner_history":
            return self._property_owner_history_review(request)
        rel = Path(self.name) / request.job_id / "manual-review.yml"
        target = request.archive_root / rel
        payload = {
            "record_type": "manual_acquisition_review",
            "job_id": request.job_id,
            "provider": self.name,
            "operation": request.operation,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "parameters": request.parameters,
            "status": "awaiting_review",
            "instructions": [
                "Perform the requested acquisition using the authoritative source.",
                "Save acquired files under this job's archive directory.",
                "Record source URLs, retrieval date, terms, limitations, and checksums.",
                "Do not promote acquired content to verified facts without extraction and review.",
            ],
        }
        if request.dry_run:
            return AcquisitionResult("awaiting_review", f"Would create {rel}", metadata={"planned_path": str(rel)})
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
        return AcquisitionResult("awaiting_review", f"Manual review worksheet ready: {rel}", artifacts=[target])

    search_owner = _worksheet
    search_property_owner = _worksheet
    search_property_owner_history = _worksheet
    search_parcel = _worksheet
    search_zoning = _worksheet
    search_identifier = _worksheet
    search_well_permit = _worksheet
    search_wdid = _worksheet
    download_document = _worksheet
    download_report = _worksheet
    download_map = _worksheet
    extract_acquisition_metadata = _worksheet
    query_geometry = _worksheet
    query_bbox = _worksheet
    query_point = _worksheet
    query_radius = _worksheet
    describe_layer = _worksheet
    download_features = _worksheet
    download_dataset = _worksheet
    download_raster = _worksheet
