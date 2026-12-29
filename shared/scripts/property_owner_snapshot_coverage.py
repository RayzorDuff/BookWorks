#!/usr/bin/env python3
"""Report dated-snapshot evidence coverage without treating missing history as a negative result."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any
import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from shared.property_discovery import owner_snapshot_records

HISTORY_ROOT = ROOT / "catalogs" / "property-ownership-histories"
QUEUE_ROOT = ROOT / "research" / "acquisition-queue" / "jobs"
DEFAULT_TARGETS = ROOT / "research" / "property-discovery" / "ownership-snapshot-targets.yml"
COMPLETE_STATUSES = {"complete", "reviewed-negative", "not-applicable"}


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return data


def load_histories() -> list[dict[str, Any]]:
    rows = []
    for path in sorted(HISTORY_ROOT.glob("*.yml")):
        data = load_yaml(path)
        if data.get("record_type") != "property_ownership_history":
            continue
        if (data.get("review") or {}).get("state") == "excluded":
            continue
        rows.append(data)
    return rows



def load_job_states(queue_root: Path = QUEUE_ROOT) -> dict[str, dict[str, Any]]:
    states: dict[str, dict[str, Any]] = {}
    for path in sorted(queue_root.glob("*.yml")):
        data = load_yaml(path)
        if data.get("record_type") != "acquisition_job" or not data.get("id"):
            continue
        metadata = data.get("result_metadata") or {}
        states[str(data["id"])] = {
            "status": str(data.get("status") or "unknown"),
            "review_outcome": metadata.get("review_outcome"),
            "property_ownership_history_count": metadata.get("property_ownership_history_count"),
        }
    return states


def effective_historical_search_status(
    jurisdiction: dict[str, Any],
    job_states: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any] | None]:
    configured = str(jurisdiction.get("historical_search_status") or "pending")
    job_id = str(jurisdiction.get("acquisition_job_id") or "")
    if not job_id:
        return configured, None
    observed = job_states.get(job_id)
    if observed is None:
        return configured, None
    job_status = str(observed.get("status") or "unknown")
    outcome = str(observed.get("review_outcome") or "")
    if job_status == "completed":
        if outcome == "no_history_matches":
            return "reviewed-negative", observed
        if outcome == "histories_found":
            return "complete", observed
        return "partial", observed
    if job_status in {"queued", "running", "awaiting_review", "retryable", "failed"}:
        return job_status, observed
    return configured, observed

def build_report(targets: dict[str, Any], histories: list[dict[str, Any]], job_states: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    owner_ids = [str(x) for x in targets.get("owner_ids") or []]
    jurisdictions = targets.get("jurisdictions") or []
    job_states = job_states or {}
    history_counts: dict[tuple[str, str], int] = {}
    for history in histories:
        jurisdiction = history.get("jurisdiction") or {}
        key = (str(jurisdiction.get("state") or "").upper(), str(jurisdiction.get("county") or ""))
        history_counts[key] = history_counts.get(key, 0) + 1

    snapshots = []
    for target in targets.get("snapshots") or []:
        as_of = str(target.get("as_of_date") or "")
        scopes = {str(x) for x in target.get("scopes") or []}
        matching = owner_snapshot_records(histories, as_of_date=as_of, owner_ids=owner_ids or None)
        required = []
        incomplete = []
        for jurisdiction in jurisdictions:
            j_scopes = {str(x) for x in jurisdiction.get("scopes") or []}
            if scopes and not (scopes & j_scopes):
                continue
            state = str(jurisdiction.get("state") or "").upper()
            county = str(jurisdiction.get("county") or "")
            configured_status = str(jurisdiction.get("historical_search_status") or "pending")
            status, observed_job = effective_historical_search_status(jurisdiction, job_states)
            row = {
                "state": state,
                "county": county,
                "scopes": list(jurisdiction.get("scopes") or []),
                "configured_historical_search_status": configured_status,
                "historical_search_status": status,
                "ownership_history_record_count": history_counts.get((state, county), 0),
            }
            if jurisdiction.get("acquisition_job_id"):
                row["acquisition_job_id"] = jurisdiction["acquisition_job_id"]
                row["acquisition_job_status"] = observed_job.get("status") if observed_job else "not_found"
                if observed_job and observed_job.get("review_outcome") is not None:
                    row["acquisition_review_outcome"] = observed_job.get("review_outcome")
            if jurisdiction.get("note"):
                row["note"] = jurisdiction["note"]
            required.append(row)
            if status not in COMPLETE_STATUSES:
                incomplete.append(f"{county}, {state}")
        snapshots.append({
            "as_of_date": as_of,
            "evidence_question": target.get("evidence_question"),
            "documented_property_count": len(matching),
            "documented_properties": [{
                "ownership_history_id": row.get("id"),
                "property_index_id": (row.get("property") or {}).get("property_index_id"),
                "property_address": (row.get("property") or {}).get("property_address"),
                "identifiers": (row.get("property") or {}).get("identifiers") or {},
                "matching_intervals": row.get("matching_intervals") or [],
            } for row in matching],
            "jurisdiction_coverage": required,
            "incomplete_jurisdictions": incomplete,
            "snapshot_complete": not incomplete,
        })
    return {
        "record_type": "property_ownership_snapshot_coverage",
        "owner_ids": owner_ids,
        "history_record_count": len(histories),
        "snapshots": snapshots,
        "completion_rule": targets.get("completion_rule"),
        "limitations": [
            "Documented-property counts include only ownership intervals whose known valid_from/valid_to boundaries cover the target date.",
            "A missing property or jurisdiction history is not evidence that the configured owners held no property there on the target date.",
            "Current assessor observations with no documented valid_from date do not enter historical snapshots.",
            "For jurisdictions linked to a historical acquisition job, the current durable job state supersedes a stale configured queued/pending label; only completed histories_found or no_history_matches reviews close that jurisdiction.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets", default=str(DEFAULT_TARGETS))
    parser.add_argument("--out")
    args = parser.parse_args()
    targets = load_yaml(Path(args.targets).expanduser())
    report = build_report(targets, load_histories(), load_job_states())
    rendered = yaml.safe_dump(report, sort_keys=False, allow_unicode=True, width=110)
    if args.out:
        target = Path(args.out).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
