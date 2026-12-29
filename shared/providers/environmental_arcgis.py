#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import replace
from typing import Any

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from .base import AcquisitionRequest, AcquisitionResult, ProviderError


class _FixedArcGISLayerProvider(ArcGISFeatureServiceProvider):
    """Source-specific identity and policy over the reusable ArcGIS transport."""

    layer_url = ""
    authority = ""
    source_home = ""
    verification_note = ""
    default_out_fields = "*"
    supported_operations = ("describe_layer", "query_geometry", "query_bbox")

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    def _request(self, request: AcquisitionRequest) -> AcquisitionRequest:
        parameters = dict(request.parameters)
        if parameters.get("layer_url") or parameters.get("item_id"):
            raise ProviderError(
                f"Provider '{self.name}' uses a fixed authoritative layer; layer_url/item_id overrides are not allowed"
            )
        parameters["layer_url"] = self.layer_url
        parameters.setdefault("out_fields", self.default_out_fields)
        # Complex county parcel polygons can exceed practical GET URL limits on
        # ArcGIS MapServer query endpoints. Query the compact parcel envelope
        # remotely, then clip returned candidate features to the exact AOI locally.
        parameters.setdefault("remote_geometry_mode", "bbox")
        parameters.setdefault("clip_to_aoi", True)
        return replace(request, parameters=parameters)

    def _decorate(self, result: AcquisitionResult) -> AcquisitionResult:
        result.metadata.update({
            "authority": self.authority,
            "service_url": self.layer_url,
            "source_home": self.source_home,
            "verification_note": self.verification_note,
        })
        return result

    def describe_layer(self, request: AcquisitionRequest) -> AcquisitionResult:
        return self._decorate(super().describe_layer(self._request(request)))

    def query_geometry(self, request: AcquisitionRequest) -> AcquisitionResult:
        return self._decorate(super()._query(self._request(request)))

    def query_bbox(self, request: AcquisitionRequest) -> AcquisitionResult:
        return self._decorate(super()._query(self._request(request)))


class FEMANFHLProvider(_FixedArcGISLayerProvider):
    """Acquire current effective FEMA NFHL flood-hazard polygons."""

    name = "fema-nfhl"
    version = "2"
    layer_url = "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28"
    authority = "Federal Emergency Management Agency (FEMA)"
    source_home = "https://www.fema.gov/flood-maps/national-flood-hazard-layer"
    verification_note = (
        "NFHL is the current effective FEMA flood-hazard layer where digital coverage exists. "
        "An intersecting feature is screening evidence, not a parcel survey or elevation certificate."
    )


class USFWSNWIProvider(_FixedArcGISLayerProvider):
    """Acquire USFWS National Wetlands Inventory polygons."""

    name = "usfws-nwi"
    version = "2"
    layer_url = "https://fwspublicservices.wim.usgs.gov/wetlandsmapservice/rest/services/Wetlands/MapServer/0"
    authority = "U.S. Fish and Wildlife Service National Wetlands Inventory (NWI)"
    source_home = "https://www.fws.gov/program/national-wetlands-inventory/web-mapping-services"
    verification_note = (
        "NWI maps wetland and deepwater habitats for resource screening. It does not establish "
        "jurisdictional wetland boundaries or substitute for field delineation."
    )
