from __future__ import annotations

from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import re
import unicodedata
from typing import Any, Iterable

import yaml


IDENTIFIER_FIELDS = ("parcel_number", "account_number", "schedule_number", "source_record_identifier")


def normalize_owner_name(value: str) -> str:
    """Normalize a recorded owner name for comparison without reordering name parts."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold().replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())




ALLOWED_OWNER_MATCH_BASES = {"exact_variant", "normalized_variant", "joint_owner_component", "manual_review"}


def _component_matches_variant(component: str, search_variant: str) -> bool:
    component_norm = normalize_owner_name(component)
    search_norm = normalize_owner_name(search_variant)
    if not component_norm or not search_norm:
        return False
    if component_norm == search_norm:
        return True
    component_tokens = component_norm.split()
    search_tokens = search_norm.split()
    if not all(token in component_tokens for token in search_tokens):
        return False
    extras = [token for token in component_tokens if token not in search_tokens]
    return bool(extras) and all(len(token) == 1 for token in extras)


def owner_match_basis(observed: str, search_variant: str) -> str | None:
    """Classify an owner-field match using only schema-supported review states.

    Exact normalized names and names differing only by middle initials are treated
    as normalized variants. When the same match occurs inside a delimited joint-
    owner field, it is recorded as a joint-owner component. Broader token
    containment is retained only as manual-review evidence.
    """
    observed_norm = normalize_owner_name(observed)
    search_norm = normalize_owner_name(search_variant)
    if not observed_norm or not search_norm:
        return None
    if observed_norm == search_norm:
        return "normalized_variant"

    components = [
        part.strip()
        for part in re.split(r"\s*(?:/|&|\band\b)\s*", str(observed or ""), flags=re.IGNORECASE)
        if part.strip()
    ]
    if len(components) > 1 and any(
        _component_matches_variant(component, search_variant) for component in components
    ):
        return "joint_owner_component"
    if len(components) == 1 and _component_matches_variant(components[0], search_variant):
        return "normalized_variant"

    observed_tokens = observed_norm.split()
    search_tokens = search_norm.split()
    if all(token in observed_tokens for token in search_tokens):
        return "manual_review"
    return None


def slugify(value: str) -> str:
    text = normalize_owner_name(value).replace(" ", "-")
    return text or "unknown"


def load_owner_definition(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: owner discovery definition must be a YAML mapping")
    return data


OWNER_SEARCH_MODES = {"current", "historical", "as_of_date"}


def _iso_date(value: str | date, *, field: str) -> str:
    text = value.isoformat() if isinstance(value, date) else str(value or "").strip()
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise ValueError(f"{field} must be YYYY-MM-DD") from exc


def owner_search_requests(
    definition: dict[str, Any],
    county: str,
    *,
    state: str | None = None,
    mode: str = "current",
    as_of_date: str | date | None = None,
) -> list[dict[str, Any]]:
    """Build deterministic provider-neutral current or historical owner-search requests.

    The owner definition's ``state`` remains the backwards-compatible default.
    A later search may override it when the same configured people are searched in another
    jurisdiction. Historical and as-of-date searches use a distinct provider operation
    so a current-owner adapter cannot silently masquerade as a title-history source.
    """
    county = str(county or "").strip()
    if not county:
        raise ValueError("county is required for owner discovery")
    resolved_state = str(state or definition.get("state") or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", resolved_state):
        raise ValueError("state must be a two-letter abbreviation")
    mode = str(mode or "current").strip().lower()
    if mode not in OWNER_SEARCH_MODES:
        raise ValueError(f"owner discovery mode must be one of {sorted(OWNER_SEARCH_MODES)}")
    resolved_as_of = None
    if mode == "as_of_date":
        if as_of_date is None:
            raise ValueError("as_of_date is required when owner discovery mode is as_of_date")
        resolved_as_of = _iso_date(as_of_date, field="as_of_date")
    elif as_of_date is not None:
        raise ValueError("as_of_date is only valid when owner discovery mode is as_of_date")

    operation = "search_property_owner" if mode == "current" else "search_property_owner_history"
    definition_id = str(definition.get("id") or "").strip()
    requests: list[dict[str, Any]] = []
    for owner in definition.get("owners") or []:
        for variant in owner.get("search_variants") or []:
            parameters = {
                "owner_definition_id": definition_id,
                "owner_id": str(owner["id"]),
                "canonical_owner_name": str(owner["canonical_name"]),
                "owner_name": str(variant),
                "state": resolved_state,
                "county": county,
            }
            if mode != "current":
                parameters["ownership_mode"] = mode
            if resolved_as_of is not None:
                parameters["as_of_date"] = resolved_as_of
            requests.append({"operation": operation, "parameters": parameters})
    return requests


def _norm_identifier(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


def candidate_identity_keys(candidate: dict[str, Any]) -> tuple[tuple[str, str, str, str], ...]:
    jurisdiction = candidate.get("jurisdiction") or {}
    state = str(jurisdiction.get("state") or "").strip().upper()
    county = normalize_owner_name(str(jurisdiction.get("county") or ""))
    identifiers = candidate.get("identifiers") or {}
    keys: list[tuple[str, str, str, str]] = []
    for field in IDENTIFIER_FIELDS:
        value = identifiers.get(field)
        normalized = _norm_identifier(value)
        if normalized:
            keys.append((state, county, field, normalized))
    if not keys:
        raise ValueError("property candidate requires at least one authoritative source identifier")
    return tuple(keys)


def candidate_id_for(candidate: dict[str, Any]) -> str:
    state, county, kind, value = candidate_identity_keys(candidate)[0]
    return f"property-candidate-{slugify(state)}-{slugify(county)}-{slugify(kind)}-{slugify(value)}"[:160].rstrip("-")


def candidates_overlap(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return bool(set(candidate_identity_keys(left)) & set(candidate_identity_keys(right)))


def _merge_unique(existing: Iterable[Any], incoming: Iterable[Any]) -> list[Any]:
    merged: list[Any] = []
    seen: set[str] = set()
    for value in [*existing, *incoming]:
        marker = json.dumps(value, sort_keys=True, default=str)
        if marker not in seen:
            seen.add(marker)
            merged.append(deepcopy(value))
    return merged


def _merge_scalar_mapping(target: dict[str, Any], incoming: dict[str, Any], prefix: str, conflicts: list[str]) -> None:
    for key, value in incoming.items():
        if value in (None, "", [], {}):
            continue
        current = target.get(key)
        if current in (None, "", [], {}):
            target[key] = deepcopy(value)
        elif current != value:
            conflicts.append(f"{prefix}.{key}: existing={current!r}; incoming={value!r}")


def reconcile_property_candidates(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Merge repeated authoritative observations without silently promoting review state."""
    if not candidates_overlap(existing, incoming):
        raise ValueError("property candidates do not share a county/parcel-or-account identity")

    result = deepcopy(existing)
    conflicts = list((result.get("reconciliation") or {}).get("conflicts") or [])

    result.setdefault("ownership", {})["observed_names"] = _merge_unique(
        (result.get("ownership") or {}).get("observed_names") or [],
        (incoming.get("ownership") or {}).get("observed_names") or [],
    )
    result["ownership"]["matches"] = _merge_unique(
        (result.get("ownership") or {}).get("matches") or [],
        (incoming.get("ownership") or {}).get("matches") or [],
    )
    existing_match = result["ownership"].get("match_status", "unreviewed")
    incoming_match = (incoming.get("ownership") or {}).get("match_status", "unreviewed")
    if existing_match == "unreviewed" and incoming_match in {"ambiguous", "rejected"}:
        result["ownership"]["match_status"] = incoming_match
    elif existing_match not in {incoming_match, "unreviewed"} and incoming_match != "unreviewed":
        conflicts.append(f"ownership.match_status: existing={existing_match!r}; incoming={incoming_match!r}")

    result.setdefault("identifiers", {})
    _merge_scalar_mapping(result["identifiers"], incoming.get("identifiers") or {}, "identifiers", conflicts)

    result.setdefault("property", {})
    _merge_scalar_mapping(result["property"], incoming.get("property") or {}, "property", conflicts)

    existing_classification = result.setdefault("classification", {})
    for key, value in (incoming.get("classification") or {}).items():
        if isinstance(value, list):
            existing_classification[key] = _merge_unique(existing_classification.get(key) or [], value)
        elif value not in (None, "", "unknown"):
            current = existing_classification.get(key)
            if current in (None, "", "unknown"):
                existing_classification[key] = value
            elif current != value:
                conflicts.append(f"classification.{key}: existing={current!r}; incoming={value!r}")

    result.setdefault("provenance", {})["observations"] = _merge_unique(
        (result.get("provenance") or {}).get("observations") or [],
        (incoming.get("provenance") or {}).get("observations") or [],
    )

    result["sources"] = _merge_unique(result.get("sources") or [], incoming.get("sources") or [])
    result["open_questions"] = _merge_unique(result.get("open_questions") or [], incoming.get("open_questions") or [])
    result["review_notes"] = _merge_unique(result.get("review_notes") or [], incoming.get("review_notes") or [])

    if conflicts:
        result.setdefault("reconciliation", {})["conflicts"] = _merge_unique(
            (result.get("reconciliation") or {}).get("conflicts") or [], conflicts
        )
        result.setdefault("review", {})["state"] = "needs-review"
        if result.get("ownership", {}).get("match_status") == "confirmed":
            result["ownership"]["match_status"] = "ambiguous"
        result["status"] = "review"
        result["confidence"] = "unknown"

    return result

def ownership_history_identity_keys(history: dict[str, Any]) -> tuple[tuple[str, str, str, str], ...]:
    """Stable identity for one property/owner history record."""
    jurisdiction = history.get("jurisdiction") or {}
    state = str(jurisdiction.get("state") or "").strip().upper()
    county = normalize_owner_name(str(jurisdiction.get("county") or ""))
    identifiers = history.get("property") or {}
    owner_ids = sorted(str(item.get("owner_id") or "") for item in history.get("owners") or [] if item.get("owner_id"))
    owner_key = "+".join(owner_ids)
    if not owner_key:
        raise ValueError("property ownership history requires at least one owner identity")
    keys = []
    for field in IDENTIFIER_FIELDS:
        value = (identifiers.get("identifiers") or {}).get(field)
        normalized = _norm_identifier(value)
        if normalized:
            keys.append((state, county, f"{field}:{owner_key}", normalized))
    if not keys:
        property_index_id = _norm_identifier(identifiers.get("property_index_id"))
        if property_index_id:
            keys.append((state, county, f"property_index_id:{owner_key}", property_index_id))
    if not keys:
        raise ValueError("property ownership history requires a property index or authoritative property identifier")
    return tuple(keys)


def ownership_history_id_for(history: dict[str, Any]) -> str:
    state, county, kind, value = ownership_history_identity_keys(history)[0]
    owner_key = kind.split(":", 1)[1]
    identifier_kind = kind.split(":", 1)[0]
    return (
        f"property-ownership-{slugify(state)}-{slugify(county)}-"
        f"{slugify(identifier_kind)}-{slugify(value)}-{slugify(owner_key)}"
    )[:180].rstrip("-")


def reconcile_property_ownership_histories(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Merge repeated history evidence without erasing prior transfer/interval provenance."""
    if not (set(ownership_history_identity_keys(existing)) & set(ownership_history_identity_keys(incoming))):
        raise ValueError("property ownership histories do not share a property/owner identity")
    result = deepcopy(existing)
    result["sources"] = _merge_unique(result.get("sources") or [], incoming.get("sources") or [])
    result["intervals"] = _merge_unique(result.get("intervals") or [], incoming.get("intervals") or [])
    result["events"] = _merge_unique(result.get("events") or [], incoming.get("events") or [])
    result.setdefault("provenance", {})["observations"] = _merge_unique(
        (result.get("provenance") or {}).get("observations") or [],
        (incoming.get("provenance") or {}).get("observations") or [],
    )
    result["open_questions"] = _merge_unique(result.get("open_questions") or [], incoming.get("open_questions") or [])
    result["review_notes"] = _merge_unique(result.get("review_notes") or [], incoming.get("review_notes") or [])
    existing_property = result.setdefault("property", {})
    incoming_property = incoming.get("property") or {}
    conflicts: list[str] = []
    for field in ("property_index_id", "candidate_id", "property_address"):
        value = incoming_property.get(field)
        if value in (None, ""):
            continue
        if existing_property.get(field) in (None, ""):
            existing_property[field] = value
        elif existing_property.get(field) != value:
            conflicts.append(f"property.{field}: existing={existing_property.get(field)!r}; incoming={value!r}")
    if conflicts:
        result.setdefault("reconciliation", {})["conflicts"] = _merge_unique(
            (result.get("reconciliation") or {}).get("conflicts") or [], conflicts
        )
        result.setdefault("review", {})["state"] = "needs-review"
        result["confidence"] = "unknown"
    return result


def ownership_interval_contains(interval: dict[str, Any], as_of_date: str | date) -> bool:
    target = date.fromisoformat(_iso_date(as_of_date, field="as_of_date"))
    start_raw = interval.get("valid_from")
    end_raw = interval.get("valid_to")
    if not start_raw:
        return False
    if target < date.fromisoformat(_iso_date(start_raw, field="valid_from")):
        return False
    if end_raw and target >= date.fromisoformat(_iso_date(end_raw, field="valid_to")):
        return False
    return True


def owner_snapshot_records(
    histories: Iterable[dict[str, Any]],
    *,
    as_of_date: str | date,
    owner_ids: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Return history records whose documented ownership interval covers a date.

    ``valid_to`` is treated as an exclusive boundary: a disposition dated 2026-02-27
    means the prior owner's interval no longer contains 2026-02-27.
    """
    target_owner_ids = {str(value) for value in (owner_ids or [])}
    matches: list[dict[str, Any]] = []
    for history in histories:
        history_owner_ids = {str(item.get("owner_id")) for item in history.get("owners") or []}
        if target_owner_ids and not (history_owner_ids & target_owner_ids):
            continue
        intervals = [item for item in history.get("intervals") or [] if ownership_interval_contains(item, as_of_date)]
        if intervals:
            item = deepcopy(history)
            item["matching_intervals"] = intervals
            matches.append(item)
    return matches
