#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import re
from typing import Any

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from .base import AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .spatial import esri_geometry_to_geojson, geometry_bounds, geometry_sha256


LOGAN_GIS_EXPERIENCE_ITEM_ID = "6092ac2be3144df59a20b36762352936"
LOGAN_GIS_EXPERIENCE_URL = (
    "https://experience.arcgis.com/experience/"
    f"{LOGAN_GIS_EXPERIENCE_ITEM_ID}"
)
LOGAN_TAX_PARCELS_ITEM_ID = "caf4db18edbf4879941c69a8020c4c5a"
LOGAN_TAX_PARCELS_LAYER_URL = (
    "https://services.arcgis.com/4YineAQdtmx0tv46/arcgis/rest/services/"
    "TaxParcel_public_7618b62ab58b4faba819d7df4ba65ca5/FeatureServer/0"
)
OUT_FIELDS = ",".join((
    "OBJECTID",
    "lowparcelid",
    "parcelid",
    "statedarea",
    "lglstartdt",
    "usecd",
    "usedscrp",
    "classcd",
    "classdscrp",
    "siteaddress",
    "prprtydscrp",
    "ownernme1",
    "ownernme2",
    "waterserv",
    "sewerserv",
    "lastupdate",
))


def _sql_literal(value: str) -> str:
    return value.replace("'", "''")


def _normalized_parcel(value: Any) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "", str(value or "")).upper()


def _parse_stated_area(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    # Logan's ArcGIS field is text because urban records can use non-acre units.
    # Only accept a leading numeric acreage-like value and leave the raw string in metadata.
    match = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*(?:AC|ACRE|ACRES)?\b", text, flags=re.I)
    return float(match.group(1)) if match else None


class LoganCountyGISProvider(ArcGISFeatureServiceProvider):
    """Acquire exact Logan County parcel polygons from the county-linked GIS service."""

    name = "logan-county-gis"
    version = "1"
    supported_operations = ("search_parcel",)

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    @staticmethod
    def _required_parcel(request: AcquisitionRequest) -> str:
        parcel = _normalized_parcel(
            request.parameters.get("parcel_number")
            or request.parameters.get("parcel")
            or request.parameters.get("parcel_id")
        )
        if not parcel:
            raise ProviderError("Logan County GIS search requires parcel_number")
        return parcel

    def search_parcel(self, request: AcquisitionRequest) -> AcquisitionResult:
        state = str(request.parameters.get("state") or "CO").strip().upper()
        county = str(request.parameters.get("county") or "Logan").strip().casefold()
        if state != "CO" or county not in {"logan", "logan county"}:
            raise ProviderError("Logan County GIS search requires state=CO and county=Logan")

        parcel = self._required_parcel(request)
        escaped = _sql_literal(parcel)
        where = f"parcelid = '{escaped}' OR lowparcelid = '{escaped}'"
        aoi_id = str(
            request.parameters.get("output_aoi_id")
            or f"aoi-logan-parcel-{parcel.lower()}"
        )
        metadata: dict[str, Any] = {
            "authority": "Logan County Assessor GIS Mapping / county-linked public ArcGIS parcel service",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "state": "CO",
            "county": "Logan",
            "parcel_number": parcel,
            "official_experience_item_id": LOGAN_GIS_EXPERIENCE_ITEM_ID,
            "official_experience_url": LOGAN_GIS_EXPERIENCE_URL,
            "tax_parcels_item_id": LOGAN_TAX_PARCELS_ITEM_ID,
            "layer_url": LOGAN_TAX_PARCELS_LAYER_URL,
            "where": where,
            "out_fields": OUT_FIELDS,
            "planned_output_aoi_id": aoi_id,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": (
                "The public county-linked parcel polygon is a reusable mapping baseline, not a survey. "
                "Logan County Assessor parcel-detail records remain controlling for administrative acreage, "
                "ownership, and land-line classification; recorded instruments remain controlling for title history."
            ),
            "privacy_note": "Owner postal-address fields are intentionally excluded from the query and archive.",
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = f"{self.name}/{request.job_id}"
            return AcquisitionResult(
                "completed",
                f"Would query Logan County GIS TaxParcels for exact parcel {parcel} and create {aoi_id}",
                metadata=metadata,
            )

        features, pages = self.client.query_features(
            LOGAN_TAX_PARCELS_LAYER_URL,
            where=where,
            out_fields=OUT_FIELDS,
            return_geometry=True,
            out_sr=4326,
        )
        # Retain only features whose actual parcel identifiers exactly normalize to the request.
        exact: list[dict[str, Any]] = []
        for feature in features:
            attrs = feature.get("attributes")
            if not isinstance(attrs, dict) or not ({"parcelid", "lowparcelid"} & attrs.keys()):
                raise ProviderSchemaError("Logan County GIS feature lacks the parcelid/lowparcelid attributes")
            ids = {
                _normalized_parcel(attrs.get("parcelid")),
                _normalized_parcel(attrs.get("lowparcelid")),
            }
            if parcel in ids:
                exact.append(feature)

        payload = {
            "authority": metadata["authority"],
            "layer_url": LOGAN_TAX_PARCELS_LAYER_URL,
            "where": where,
            "parcel_number": parcel,
            "queried_fields": OUT_FIELDS.split(","),
            "features": exact,
            "raw_feature_count": len(features),
            "page_count": len(pages),
        }
        artifact = self._archive(request, payload, "parcel")
        metadata.update({
            "raw_result_count": len(features),
            "result_count": len(exact),
            "response_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
        })
        if len(exact) == 0:
            return AcquisitionResult(
                "partial",
                f"Logan County GIS returned no exact TaxParcels polygon for parcel {parcel}",
                artifacts=[artifact],
                metadata=metadata,
            )
        if len(exact) > 1:
            raise ProviderError(
                f"Logan County GIS returned {len(exact)} exact parcel polygons for {parcel}; manual review required"
            )

        feature = exact[0]
        attrs = feature.get("attributes")
        if not isinstance(attrs, dict):
            raise ProviderError("Logan County GIS parcel result is missing attributes")
        reported_parcel = _normalized_parcel(attrs.get("parcelid"))
        reported_low_parcel = _normalized_parcel(attrs.get("lowparcelid"))
        if parcel not in {reported_parcel, reported_low_parcel}:
            raise ProviderError("Logan County GIS result does not match the requested parcel identifier")

        geometry = esri_geometry_to_geojson(feature.get("geometry"))
        bounds = list(geometry_bounds(geometry))
        digest = geometry_sha256(geometry)
        stated_area_raw = attrs.get("statedarea")
        stated_area_acres = _parse_stated_area(stated_area_raw)
        metadata.update({
            "reported_parcel_id": attrs.get("parcelid"),
            "reported_low_parcel_id": attrs.get("lowparcelid"),
            "reported_stated_area": stated_area_raw,
            "reported_stated_area_acres": stated_area_acres,
            "reported_legal_start_date": attrs.get("lglstartdt"),
            "reported_use_code": attrs.get("usecd"),
            "reported_use_description": attrs.get("usedscrp"),
            "reported_class_code": attrs.get("classcd"),
            "reported_class_description": attrs.get("classdscrp"),
            "reported_site_address": attrs.get("siteaddress"),
            "reported_property_description": attrs.get("prprtydscrp"),
            "reported_owner1": attrs.get("ownernme1"),
            "reported_owner2": attrs.get("ownernme2"),
            "reported_water_service": attrs.get("waterserv"),
            "reported_sewer_service": attrs.get("sewerserv"),
            "reported_last_update": attrs.get("lastupdate"),
            "geometry_sha256": digest,
            "geometry_bounds": bounds,
        })
        if request.parameters.get("expected_assessor_acres") is not None:
            expected = float(request.parameters["expected_assessor_acres"])
            metadata["expected_assessor_acres"] = expected
            if stated_area_acres is not None:
                metadata["stated_area_difference_from_assessor"] = stated_area_acres - expected

        expected_owner_token = str(request.parameters.get("expected_owner_token") or "").strip().casefold()
        if expected_owner_token:
            owners = " ".join(str(attrs.get(k) or "") for k in ("ownernme1", "ownernme2")).casefold()
            if expected_owner_token not in owners:
                raise ProviderError(
                    f"Logan County GIS parcel {parcel} no longer contains expected owner token {expected_owner_token!r}; manual review required"
                )

        aoi = {
            "id": aoi_id,
            "title": str(request.parameters.get("aoi_title") or f"Logan County parcel {parcel}"),
            "summary": (
                f"Logan County Assessor GIS Mapping TaxParcels polygon for parcel {parcel}; "
                "assessor records remain controlling for administrative acreage and ownership."
            ),
            "geometry": geometry,
            "crs": {"wkid": 4326, "name": "WGS 84"},
            "source_url": LOGAN_GIS_EXPERIENCE_URL,
            "source_layer": LOGAN_TAX_PARCELS_LAYER_URL,
            "source_feature_id": str(attrs.get("OBJECTID")) if attrs.get("OBJECTID") is not None else None,
            "geometry_sha256": digest,
        }
        return AcquisitionResult(
            "completed",
            f"Archived Logan County GIS TaxParcels polygon for parcel {parcel}",
            artifacts=[artifact],
            metadata=metadata,
            aois=[aoi],
        )
