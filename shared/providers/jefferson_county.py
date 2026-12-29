#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

try:
    from shared.property_discovery import normalize_owner_name, owner_match_basis
except ImportError:  # acquisition_queue.py imports providers with shared/ on sys.path
    from property_discovery import normalize_owner_name, owner_match_basis  # type: ignore

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from .base import AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError


JEFFERSON_PARCEL_LAYER_URL = "https://mapservices2.jeffco.us/arcgis/rest/services/jMap/Parcel/MapServer/0"
OWNER_FIELDS = ("OWNNAM", "OWNNAM2", "OWNNAM3")
OUT_FIELDS = ",".join(
    (
        "OBJECTID",
        "GLOBALID",
        "PIN",
        "PARCELID",
        "AIN",
        "SCH",
        *OWNER_FIELDS,
        "PRPADDRESS",
        "PRPCTYNAM",
        "PRPSTENAM",
        "PRPZIP5",
        "TAXCLS",
        "TOTACR",
        "STTSTRC",
        "STTTYPUSE",
        "STTYRBLT",
        "VALACT",
    )
)


def _sql_literal(value: str) -> str:
    return value.replace("'", "''")


def _owner_where(search_variant: str) -> str:
    tokens = [token.upper() for token in normalize_owner_name(search_variant).split() if len(token) > 1]
    if not tokens:
        raise ProviderError("Jefferson County owner discovery requires a usable owner_name")
    field_clauses = []
    for field in OWNER_FIELDS:
        token_clauses = [f"{field} LIKE '%{_sql_literal(token)}%'" for token in tokens]
        field_clauses.append("(" + " AND ".join(token_clauses) + ")")
    return "(" + " OR ".join(field_clauses) + ")"


def _number(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _integer(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _property_address(attributes: dict[str, Any]) -> str | None:
    parts = [
        str(attributes.get("PRPADDRESS") or "").strip(),
        str(attributes.get("PRPCTYNAM") or "").strip(),
        str(attributes.get("PRPSTENAM") or "").strip(),
        str(attributes.get("PRPZIP5") or "").strip(),
    ]
    parts = [part for part in parts if part]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    street, *locality = parts
    return f"{street}, {' '.join(locality)}"


class JeffersonCountyProvider(ArcGISFeatureServiceProvider):
    """Discover Jefferson County parcel candidates through the county parcel layer."""

    name = "jefferson-county"
    version = "1"
    supported_operations = ("search_property_owner",)

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    @staticmethod
    def _validate_jurisdiction(request: AcquisitionRequest) -> None:
        state = str(request.parameters.get("state") or "CO").strip().upper()
        county = str(request.parameters.get("county") or "Jefferson").strip().casefold()
        if state != "CO" or county not in {"jefferson", "jefferson county"}:
            raise ProviderError("Jefferson County owner discovery requires state=CO and county=Jefferson")

    @staticmethod
    def _required_owner(request: AcquisitionRequest) -> str:
        value = request.parameters.get("owner_name")
        if value is None or not str(value).strip():
            raise ProviderError("Jefferson County owner discovery requires owner_name")
        return str(value).strip()

    @staticmethod
    def _property_candidates(request: AcquisitionRequest, features: list[dict[str, Any]]) -> list[dict[str, Any]]:
        search_variant = JeffersonCountyProvider._required_owner(request)
        canonical_name = str(request.parameters.get("canonical_owner_name") or search_variant).strip()
        owner_definition_id = str(request.parameters.get("owner_definition_id") or "unspecified-owner-definition").strip()
        owner_id = str(request.parameters.get("owner_id") or "unspecified-owner").strip()
        candidates: list[dict[str, Any]] = []

        for feature in features:
            attributes = feature.get("attributes")
            if not isinstance(attributes, dict):
                raise ProviderSchemaError("Jefferson County parcel result lacks attributes")
            missing = [field for field in OWNER_FIELDS if field not in attributes]
            if missing:
                raise ProviderSchemaError(
                    f"Jefferson County parcel result lacks owner attribute(s): {', '.join(missing)}"
                )
            observed_names = [
                str(attributes.get(field) or "").strip()
                for field in OWNER_FIELDS
                if str(attributes.get(field) or "").strip()
            ]
            matches = []
            for observed in observed_names:
                basis = owner_match_basis(observed, search_variant)
                if basis is None:
                    continue
                matches.append(
                    {
                        "owner_definition_id": owner_definition_id,
                        "owner_id": owner_id,
                        "canonical_name": canonical_name,
                        "search_variant": search_variant,
                        "match_basis": basis,
                    }
                )
            if not matches:
                continue

            parcel = str(attributes.get("AIN") or attributes.get("PARCELID") or attributes.get("PIN") or "").strip() or None
            schedule = str(attributes.get("SCH") or "").strip() or None
            source_record = str(
                attributes.get("GLOBALID")
                or attributes.get("AIN")
                or attributes.get("PARCELID")
                or attributes.get("PIN")
                or attributes.get("OBJECTID")
                or ""
            ).strip() or None
            if not any((parcel, schedule, source_record)):
                raise ProviderError("Jefferson County owner result lacks a stable parcel/source identifier")

            candidates.append(
                {
                    "title": f"Jefferson County candidate {parcel or schedule or source_record}",
                    "summary": "Jefferson County parcel-layer owner result requiring owner-match review.",
                    "source_artifact_index": 0,
                    "jurisdiction": {"state": "CO", "county": "Jefferson"},
                    "ownership": {"observed_names": observed_names, "matches": matches},
                    "identifiers": {
                        "parcel_number": parcel,
                        "account_number": None,
                        "schedule_number": schedule,
                        "source_record_identifier": source_record,
                    },
                    "property": {
                        "property_address": _property_address(attributes),
                        "property_class": str(attributes.get("TAXCLS") or "").strip() or None,
                        "property_use": str(attributes.get("STTTYPUSE") or "").strip() or None,
                        "acreage": _number(attributes.get("TOTACR")),
                        "improvement_type": str(attributes.get("STTSTRC") or "").strip() or None,
                        "year_built": _integer(attributes.get("STTYRBLT")),
                        "assessor_value": _number(attributes.get("VALACT")),
                    },
                    "classification": {"dryland_farm_status": "unknown", "rental_status": "unknown"},
                    "open_questions": ["Confirm owner identity before classification or publication selection."],
                    "review_notes": [],
                }
            )
        return candidates

    def search_property_owner(self, request: AcquisitionRequest) -> AcquisitionResult:
        self._validate_jurisdiction(request)
        owner = self._required_owner(request)
        where = _owner_where(owner)
        metadata = {
            "authority": "Jefferson County, Colorado Assessor / GIS",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": "owner_name",
            "query_value": owner,
            "layer_url": JEFFERSON_PARCEL_LAYER_URL,
            "where": where,
            "out_fields": OUT_FIELDS,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "terms_note": "Jefferson County publishes parcel/property data as an informational public service; source limitations remain authoritative metadata.",
            "verification_note": "Acquisition archives source results and does not confirm owner identity, rental use, or publication eligibility.",
        }
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would query Jefferson County parcel owner fields for owner_name={owner}",
                metadata=metadata,
            )

        features, pages = self.client.query_features(
            JEFFERSON_PARCEL_LAYER_URL,
            where=where,
            out_fields=OUT_FIELDS,
            return_geometry=False,
            page_size=1000,
        )
        payload = {
            "source": {"layer_url": JEFFERSON_PARCEL_LAYER_URL},
            "query": {"where": where, "out_fields": OUT_FIELDS, "return_geometry": False},
            "features": features,
            "page_count": len(pages),
        }
        artifact = self._archive(request, payload, "owner-search")
        candidates = self._property_candidates(request, features)
        metadata.update(
            {
                "candidate_feature_count": len(features),
                "page_count": len(pages),
                "property_candidate_count": len(candidates),
                "owner_result_parcels": [
                    candidate["identifiers"].get("parcel_number")
                    for candidate in candidates
                    if candidate["identifiers"].get("parcel_number")
                ],
            }
        )
        return AcquisitionResult(
            "completed",
            f"Archived Jefferson County parcel owner search for owner_name={owner}",
            [artifact],
            metadata,
            property_candidates=candidates,
        )
