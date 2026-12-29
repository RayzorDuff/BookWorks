#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from .base import AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError


LAYER_URL = "https://giscat.ne.gov/enterprise/rest/services/StatewideParcelsExternal/FeatureServer/0"
COUNTY_FIPS = {
    "cheyenne": "033",
    "deuel": "049",
    "kimball": "105",
}
OUT_FIELDS = ",".join((
    "OBJECTID", "State_PID", "Parcel_ID", "Situs_Address", "Ph_Full_Address",
    "Legal_Description", "Twn", "Sect", "Rng", "Rng_Direction", "Qrt",
    "Acres_Deeded", "GIS_Acres", "Subdivision", "County_ID", "ASSRLOC",
    "Total_Assessed_Value", "Land_Value", "Improvements_Value", "Other_Impr_Value",
    "Ag_Land_Value", "Classification_Code", "Property_Parcel_Status",
    "Property_Parcel_Type", "Zoning", "Property_SubClass", "Irrigation_Type",
    "Ownership_Type", "Source_Document", "Sales_Date", "Sales_Value",
    "Sale_Useability", "CAMAUpdate", "ShapeUpdate", "Parcel_URL", "BuildingYear",
))


def _sql_literal(value: str) -> str:
    return value.replace("'", "''")



class NebraskaStatewideParcelsProvider(ArcGISFeatureServiceProvider):
    """Enrich a known Nebraska parcel from the statewide assessor parcel layer.

    The statewide service is compiled from county CAMA/GIS data and is suitable
    for parcel identity, acreage, land-use/classification, values, sale fields,
    and geometry. It deliberately does not implement owner-name discovery because
    the published layer has no owner-name field.
    """

    name = "nebraska-statewide-parcels"
    version = "1"
    supported_operations = ("search_parcel",)

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    @staticmethod
    def _required_county(request: AcquisitionRequest) -> tuple[str, str]:
        state = str(request.parameters.get("state") or "NE").strip().upper()
        county = str(request.parameters.get("county") or "").strip()
        key = county.casefold().removesuffix(" county").strip()
        if state != "NE" or key not in COUNTY_FIPS:
            raise ProviderError(
                "Nebraska statewide parcel enrichment currently requires state=NE and county=Cheyenne, Deuel, or Kimball"
            )
        return county or key.title(), COUNTY_FIPS[key]

    @staticmethod
    def _required_parcel(request: AcquisitionRequest) -> str:
        for field in ("parcel_number", "parcel_id", "parcel"):
            value = request.parameters.get(field)
            if value is not None and str(value).strip():
                return str(value).strip()
        raise ProviderError("Nebraska statewide parcel enrichment requires parcel_number")

    def search_parcel(self, request: AcquisitionRequest) -> AcquisitionResult:
        county, county_fips = self._required_county(request)
        parcel = self._required_parcel(request)
        where = f"County_ID = '{county_fips}' AND Parcel_ID = '{_sql_literal(parcel)}'"
        metadata = {
            "authority": "Nebraska County Assessors / Nebraska OCIO statewide parcel dataset",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "county": county,
            "county_fips": county_fips,
            "parcel_number": parcel,
            "layer_url": LAYER_URL,
            "where": where,
            "out_fields": OUT_FIELDS,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "owner_field_available": False,
            "verification_note": "This statewide parcel layer cannot establish owner identity because it does not publish owner names.",
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = f"{self.name}/{request.job_id}"
            return AcquisitionResult(
                "completed",
                f"Would query Nebraska statewide parcel layer for {county} County parcel {parcel}",
                metadata=metadata,
            )

        features, pages = self.client.query_features(
            LAYER_URL,
            where=where,
            out_fields=OUT_FIELDS,
            return_geometry=True,
            out_sr=4326,
        )
        for feature in features:
            attrs = feature.get("attributes")
            if not isinstance(attrs, dict) or "Parcel_ID" not in attrs:
                raise ProviderSchemaError("Nebraska statewide parcel feature lacks the Parcel_ID attribute")
        if len(features) > 1:
            raise ProviderError(
                f"Nebraska statewide parcel query returned {len(features)} records for county={county} parcel={parcel}; manual review required"
            )
        payload = {
            "layer_url": LAYER_URL,
            "where": where,
            "county": county,
            "county_fips": county_fips,
            "parcel_number": parcel,
            "features": features,
            "page_count": len(pages),
        }
        artifact = self._archive(request, payload, "parcel")
        if features:
            attrs = features[0].get("attributes")
            if not isinstance(attrs, dict):
                raise ProviderError("Nebraska statewide parcel feature is missing attributes")
            metadata["state_pid"] = str(attrs.get("State_PID") or "").strip() or None
            metadata["reported_parcel_id"] = str(attrs.get("Parcel_ID") or "").strip() or None
            metadata["reported_gis_acres"] = attrs.get("GIS_Acres")
            metadata["reported_deeded_acres"] = attrs.get("Acres_Deeded")
            metadata["reported_classification_code"] = attrs.get("Classification_Code")
            metadata["reported_irrigation_type"] = attrs.get("Irrigation_Type")
            metadata["reported_sale_date"] = attrs.get("Sales_Date")
            metadata["reported_sale_value"] = attrs.get("Sales_Value")
        metadata.update({
            "result_count": len(features),
            "response_sha256": __import__("hashlib").sha256(artifact.read_bytes()).hexdigest(),
            "normalization_note": "Parcel attributes are archived as enrichment evidence; this provider does not emit an owner candidate because the layer contains no owner names.",
        })
        return AcquisitionResult(
            "completed",
            f"Archived Nebraska statewide parcel result for {county} County parcel {parcel}",
            artifacts=[artifact],
            metadata=metadata,
        )
