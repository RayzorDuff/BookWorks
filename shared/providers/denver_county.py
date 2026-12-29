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


DENVER_PARCEL_LAYER_URL = (
    "https://services1.arcgis.com/zdB7qR0BtYrg0Xpl/arcgis/rest/services/"
    "ODC_PROP_PARCELS_A/FeatureServer/245"
)
OWNER_FIELD = "OWNER_NAME"
OUT_FIELDS = ",".join(
    (
        "OBJECTID",
        "GlobalID",
        "SCHEDNUM",
        "MAPNUM",
        "BLKNUM",
        "PARCELNUM",
        "APPENDAGE",
        OWNER_FIELD,
        "SITUS_ADDRESS_LINE1",
        "SITUS_ADDRESS_LINE2",
        "SITUS_CITY",
        "SITUS_STATE",
        "SITUS_ZIP",
        "PROP_CLASS",
        "D_CLASS",
        "D_CLASS_CN",
        "ZONE_ID",
        "ZONE_10",
        "LAND_AREA",
        "RES_ORIG_YEAR_BUILT",
        "COM_ORIG_YEAR_BUILT",
        "COM_STRUCTURE_TYPE",
        "APPRAISED_TOTAL_VALUE",
        "LEGAL_DESC",
        "TOT_UNITS",
    )
)


def _sql_literal(value: str) -> str:
    return value.replace("'", "''")


def _owner_where(search_variant: str) -> str:
    tokens = [token.upper() for token in normalize_owner_name(search_variant).split() if len(token) > 1]
    if not tokens:
        raise ProviderError("Denver owner discovery requires a usable owner_name")
    return "(" + " AND ".join(
        f"{OWNER_FIELD} LIKE '%{_sql_literal(token)}%'" for token in tokens
    ) + ")"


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


def _acreage_from_square_feet(value: Any) -> float | None:
    square_feet = _number(value)
    if square_feet is None:
        return None
    return round(square_feet / 43560.0, 6)


def _property_address(attributes: dict[str, Any]) -> str | None:
    street_parts = [
        str(attributes.get("SITUS_ADDRESS_LINE1") or "").strip(),
        str(attributes.get("SITUS_ADDRESS_LINE2") or "").strip(),
    ]
    street = " ".join(part for part in street_parts if part)
    locality_parts = [
        str(attributes.get("SITUS_CITY") or "").strip(),
        str(attributes.get("SITUS_STATE") or "").strip(),
        str(attributes.get("SITUS_ZIP") or "").strip(),
    ]
    locality = " ".join(part for part in locality_parts if part)
    if street and locality:
        return f"{street}, {locality}"
    return street or locality or None


def _parcel_identifier(attributes: dict[str, Any]) -> str | None:
    schedule = str(attributes.get("SCHEDNUM") or "").strip()
    if schedule:
        return schedule
    pieces = [
        str(attributes.get("MAPNUM") or "").strip(),
        str(attributes.get("BLKNUM") or "").strip(),
        str(attributes.get("PARCELNUM") or "").strip(),
        str(attributes.get("APPENDAGE") or "").strip(),
    ]
    compact = "".join(piece for piece in pieces if piece)
    return compact or None


class DenverCountyProvider(ArcGISFeatureServiceProvider):
    """Discover Denver parcel candidates through the current Assessor parcel layer."""

    name = "denver-county"
    version = "1"
    supported_operations = ("search_property_owner",)

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    @staticmethod
    def _validate_jurisdiction(request: AcquisitionRequest) -> None:
        state = str(request.parameters.get("state") or "CO").strip().upper()
        county = str(request.parameters.get("county") or "Denver").strip().casefold()
        if state != "CO" or county not in {
            "denver",
            "denver county",
            "city and county of denver",
        }:
            raise ProviderError(
                "Denver owner discovery requires state=CO and county=Denver"
            )

    @staticmethod
    def _required_owner(request: AcquisitionRequest) -> str:
        value = request.parameters.get("owner_name")
        if value is None or not str(value).strip():
            raise ProviderError("Denver owner discovery requires owner_name")
        return str(value).strip()

    @staticmethod
    def _property_candidates(
        request: AcquisitionRequest, features: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        search_variant = DenverCountyProvider._required_owner(request)
        canonical_name = str(
            request.parameters.get("canonical_owner_name") or search_variant
        ).strip()
        owner_definition_id = str(
            request.parameters.get("owner_definition_id")
            or "unspecified-owner-definition"
        ).strip()
        owner_id = str(
            request.parameters.get("owner_id") or "unspecified-owner"
        ).strip()
        candidates: list[dict[str, Any]] = []

        for feature in features:
            attributes = feature.get("attributes")
            if not isinstance(attributes, dict) or OWNER_FIELD not in attributes:
                raise ProviderSchemaError(f"Denver parcel result lacks the {OWNER_FIELD} attribute")
            observed = str(attributes.get(OWNER_FIELD) or "").strip()
            if not observed:
                continue
            basis = owner_match_basis(observed, search_variant)
            if basis is None:
                continue

            parcel = _parcel_identifier(attributes)
            schedule = str(attributes.get("SCHEDNUM") or "").strip() or None
            source_record = str(
                attributes.get("GlobalID")
                or attributes.get("SCHEDNUM")
                or attributes.get("OBJECTID")
                or ""
            ).strip() or None
            if not any((parcel, schedule, source_record)):
                raise ProviderError(
                    "Denver owner result lacks a stable parcel/source identifier"
                )

            property_use = str(attributes.get("D_CLASS_CN") or "").strip() or None
            property_class = str(attributes.get("PROP_CLASS") or "").strip() or None
            improvement_type = str(attributes.get("COM_STRUCTURE_TYPE") or "").strip() or None
            year_built = _integer(attributes.get("RES_ORIG_YEAR_BUILT"))
            if year_built is None:
                year_built = _integer(attributes.get("COM_ORIG_YEAR_BUILT"))

            open_questions = [
                "Confirm owner identity before classification or publication selection."
            ]
            total_units = _integer(attributes.get("TOT_UNITS"))
            if total_units is not None:
                open_questions.append(
                    f"Denver Assessor reports {total_units} unit(s); confirm actual rental history before rental-atlas selection."
                )

            candidates.append(
                {
                    "title": f"Denver candidate {parcel or source_record}",
                    "summary": "Denver Assessor parcel-layer owner result requiring owner-match review.",
                    "source_artifact_index": 0,
                    "jurisdiction": {"state": "CO", "county": "Denver"},
                    "ownership": {
                        "observed_names": [observed],
                        "matches": [
                            {
                                "owner_definition_id": owner_definition_id,
                                "owner_id": owner_id,
                                "canonical_name": canonical_name,
                                "search_variant": search_variant,
                                "match_basis": basis,
                            }
                        ],
                    },
                    "identifiers": {
                        "parcel_number": parcel,
                        "account_number": None,
                        "schedule_number": schedule,
                        "source_record_identifier": source_record,
                    },
                    "property": {
                        "property_address": _property_address(attributes),
                        "property_class": property_class,
                        "property_use": property_use,
                        "acreage": _acreage_from_square_feet(attributes.get("LAND_AREA")),
                        "improvement_type": improvement_type,
                        "year_built": year_built,
                        "assessor_value": _number(attributes.get("APPRAISED_TOTAL_VALUE")),
                    },
                    "classification": {
                        "dryland_farm_status": "unknown",
                        "rental_status": "unknown",
                    },
                    "open_questions": open_questions,
                    "review_notes": [],
                }
            )
        return candidates

    def search_property_owner(self, request: AcquisitionRequest) -> AcquisitionResult:
        self._validate_jurisdiction(request)
        owner = self._required_owner(request)
        where = _owner_where(owner)
        metadata = {
            "authority": "City and County of Denver Department of Finance / Assessment Division / GIS Section",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": "owner_name",
            "query_value": owner,
            "layer_url": DENVER_PARCEL_LAYER_URL,
            "where": where,
            "out_fields": OUT_FIELDS,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "land_area_units": "square_feet",
            "terms_note": "Denver publishes the parcel layer for general reference; parcel geometry is not survey quality and source limitations remain authoritative metadata.",
            "verification_note": "Acquisition archives source results and does not confirm owner identity, rental use, or publication eligibility.",
        }
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would query Denver Assessor parcel owner field for owner_name={owner}",
                metadata=metadata,
            )

        features, pages = self.client.query_features(
            DENVER_PARCEL_LAYER_URL,
            where=where,
            out_fields=OUT_FIELDS,
            return_geometry=False,
            page_size=1000,
        )
        payload = {
            "source": {"layer_url": DENVER_PARCEL_LAYER_URL},
            "query": {
                "where": where,
                "out_fields": OUT_FIELDS,
                "return_geometry": False,
            },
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
            f"Archived Denver Assessor parcel owner search for owner_name={owner}",
            artifacts=[artifact],
            metadata=metadata,
            property_candidates=candidates,
        )
