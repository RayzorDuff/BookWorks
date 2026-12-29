#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import replace
from typing import Any

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from .base import AcquisitionRequest, AcquisitionResult, ProviderError

THREE_DHP_ROOT = "https://3dhp.nationalmap.gov/arcgis/rest/services/usgs_3dhp_all/FeatureServer"
THREE_DHP_HOME = "https://www.usgs.gov/3d-hydrography-program/access-3dhp-data-products"

DATASETS: dict[str, dict[str, Any]] = {
    "flowlines": {
        "layer": 50,
        "label": "Flowline",
        "out_fields": (
            "OBJECTID,id3dhp,featuredate,mainstemid,gnisid,gnisidlabel,featuretype,featuretypelabel,"
            "lengthkm,flowdirectionlabel,onsurfacelabel,streamorder,workunitid"
        ),
    },
    "waterbodies": {
        "layer": 60,
        "label": "Waterbody",
        "out_fields": (
            "OBJECTID,id3dhp,featuredate,mainstemid,gnisid,gnisidlabel,featuretype,featuretypelabel,"
            "areasqkm,workunitid"
        ),
    },
    "catchments": {
        "layer": 80,
        "label": "Catchment",
        "out_fields": "OBJECTID,id3dhp,featuredate,mainstemid,areasqkm,totestdrainareasqkm,workunitid",
    },
}

ALIASES = {
    "flowline": "flowlines",
    "flowlines": "flowlines",
    "waterbody": "waterbodies",
    "waterbodies": "waterbodies",
    "catchment": "catchments",
    "catchments": "catchments",
}


class USGS3DHPProvider(ArcGISFeatureServiceProvider):
    """Acquire current USGS 3D Hydrography Program features for BookWorks AOIs."""

    name = "usgs-3dhp"
    version = "1"
    supported_operations = ("describe_layer", "query_geometry", "query_bbox")

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    @staticmethod
    def _dataset(parameters: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        raw = str(parameters.get("dataset") or "").strip().lower()
        dataset = ALIASES.get(raw)
        if dataset is None:
            raise ProviderError("USGS 3DHP requires dataset: flowlines|waterbodies|catchments")
        return dataset, DATASETS[dataset]

    def _request(self, request: AcquisitionRequest) -> tuple[AcquisitionRequest, str, dict[str, Any]]:
        parameters = dict(request.parameters)
        if parameters.get("layer_url") or parameters.get("item_id") or parameters.get("layer") is not None:
            raise ProviderError(
                "Provider 'usgs-3dhp' uses fixed authoritative 3DHP layers; layer_url/item_id/layer overrides are not allowed"
            )
        dataset, spec = self._dataset(parameters)
        parameters["dataset"] = dataset
        parameters["layer_url"] = f"{THREE_DHP_ROOT}/{spec['layer']}"
        parameters.setdefault("out_fields", spec["out_fields"])
        parameters.setdefault("page_size", 2500)
        if request.aoi:
            parameters.setdefault("remote_geometry_mode", "bbox")
            parameters.setdefault("clip_to_aoi", True)
        return replace(request, parameters=parameters), dataset, spec

    @staticmethod
    def _decorate(result: AcquisitionResult, dataset: str, spec: dict[str, Any]) -> AcquisitionResult:
        result.metadata.update({
            "authority": "U.S. Geological Survey (USGS) 3D Hydrography Program (3DHP)",
            "dataset": dataset,
            "dataset_label": spec["label"],
            "service_root": THREE_DHP_ROOT,
            "source_home": THREE_DHP_HOME,
            "verification_note": (
                "3DHP is current national surface-water/hydrography mapping. Intersections are public-data screening "
                "evidence and are not site-specific regulatory, ownership, easement, drainage-design, or field-condition determinations."
            ),
        })
        return result

    def describe_layer(self, request: AcquisitionRequest) -> AcquisitionResult:
        translated, dataset, spec = self._request(request)
        return self._decorate(super().describe_layer(translated), dataset, spec)

    def query_geometry(self, request: AcquisitionRequest) -> AcquisitionResult:
        translated, dataset, spec = self._request(request)
        return self._decorate(super()._query(translated), dataset, spec)

    def query_bbox(self, request: AcquisitionRequest) -> AcquisitionResult:
        translated, dataset, spec = self._request(request)
        return self._decorate(super()._query(translated), dataset, spec)
