#!/usr/bin/env python3
from __future__ import annotations

from typing import Any

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from .base import AcquisitionRequest, AcquisitionResult, ProviderError

COSTILLA_FEATURE_SERVICE = "https://services.arcgis.com/4YineAQdtmx0tv46/ArcGIS/rest/services/CostillaCOFeatures/FeatureServer"
COSTILLA_PARCEL_LAYER = 2
COSTILLA_ASSESSOR_URL = "https://www.costillacounty.gov/assessor"
COSTILLA_PLANNING_URL = "https://www.costillacounty.gov/planning-and-zoning"


class CostillaCountyProvider(ArcGISFeatureServiceProvider):
    """Acquire Costilla County parcel geometry and joined assessor attributes."""

    name = "costilla-county"
    version = "1"
    supported_operations = (
        "search_parcel",
        "search_identifier",
        "describe_layer",
        "query_geometry",
        "query_bbox",
        "query_point",
        "query_radius",
        "download_features",
    )

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    @staticmethod
    def _parcel_layer_url() -> str:
        return f"{COSTILLA_FEATURE_SERVICE}/{COSTILLA_PARCEL_LAYER}"

    def _delegate(
        self,
        request: AcquisitionRequest,
        *,
        where: str,
        create_aoi: bool = False,
        output_aoi_id: str | None = None,
        aoi_title: str | None = None,
    ) -> AcquisitionResult:
        params = dict(request.parameters)
        params.update(
            {
                "layer_url": self._parcel_layer_url(),
                "where": where,
                "out_fields": "*",
                "require_single_feature": True,
                "create_aoi": create_aoi,
            }
        )
        if output_aoi_id:
            params["output_aoi_id"] = output_aoi_id
        if aoi_title:
            params["aoi_title"] = aoi_title
        delegated = AcquisitionRequest(
            job_id=request.job_id,
            provider=request.provider,
            operation=request.operation,
            parameters=params,
            archive_root=request.archive_root,
            dry_run=request.dry_run,
            aoi=request.aoi,
        )
        result = self._query(delegated)
        result.metadata.update(
            {
                "authority": "Costilla County, Colorado",
                "assessor_url": COSTILLA_ASSESSOR_URL,
                "planning_url": COSTILLA_PLANNING_URL,
                "parcel_layer_url": self._parcel_layer_url(),
                "verification_note": (
                    "The county parcel feature supplies mapped geometry and joined public assessor attributes. "
                    "Mapped parcel boundaries are source evidence and are not a substitute for a survey."
                ),
            }
        )
        return result

    @staticmethod
    def _required(parameters: dict[str, Any], *names: str) -> str:
        values = [str(parameters.get(name) or "").strip() for name in names]
        present = [value for value in values if value]
        if len(present) != 1:
            raise ProviderError(f"Costilla County lookup requires exactly one of: {', '.join(names)}")
        return present[0]

    def search_parcel(self, request: AcquisitionRequest) -> AcquisitionResult:
        parcel = self._required(request.parameters, "parcel", "parcel_number")
        escaped = parcel.replace("'", "''")
        aoi_id = str(request.parameters.get("output_aoi_id") or f"aoi-costilla-parcel-{parcel.lower()}")
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would query Costilla County parcel {parcel}",
                metadata={
                    "authority": "Costilla County, Colorado",
                    "provider": self.name,
                    "provider_version": self.version,
                    "parcel": parcel,
                    "parcel_field": "ParcelNum",
                    "layer_url": self._parcel_layer_url(),
                    "planned_output_aoi_id": aoi_id,
                },
            )
        result = self._delegate(
            request,
            where=f"ParcelNum='{escaped}'",
            create_aoi=True,
            output_aoi_id=aoi_id,
            aoi_title=str(request.parameters.get("aoi_title") or f"Costilla County parcel {parcel}"),
        )
        result.metadata.update({"parcel": parcel, "parcel_field": "ParcelNum"})
        return result

    def search_identifier(self, request: AcquisitionRequest) -> AcquisitionResult:
        account = self._required(request.parameters, "account", "account_number")
        escaped = account.replace("'", "''")
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would query Costilla County account {account}",
                metadata={
                    "authority": "Costilla County, Colorado",
                    "provider": self.name,
                    "provider_version": self.version,
                    "match_field": "ACCOUNTNUMBER",
                    "match_value": account,
                    "layer_url": self._parcel_layer_url(),
                },
            )
        result = self._delegate(request, where=f"ACCOUNTNUMBER='{escaped}'")
        result.metadata.update({"match_field": "ACCOUNTNUMBER", "match_value": account})
        return result
