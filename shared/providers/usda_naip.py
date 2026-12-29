#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from .base import AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .spatial import bbox_geojson, geometry_bounds, point_in_geojson_geometry, validate_geojson_geometry

NAIP_IMAGE_SERVICE = "https://apps.geo.fpac.usda.gov/geo-imagery/rest/services/naip/conus_naip/ImageServer"
NAIP_HOME = "https://www.fsa.usda.gov/online-services/fsa-online-data-resources"


class USDANAIPProvider(ArcGISFeatureServiceProvider):
    """Acquire provenance for the current USDA NAIP mosaic at parcel identify points."""

    name = "usda-naip"
    version = "5"
    supported_operations = ("describe_layer", "query_geometry", "query_bbox")
    default_out_fields = "OBJECTID,Name,Category,year_ts,ST,QQNAME,QQDATE,iDate_ts"

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    @staticmethod
    def _reject_overrides(parameters: dict[str, Any]) -> None:
        if parameters.get("layer_url") or parameters.get("item_id"):
            raise ProviderError(
                "Provider 'usda-naip' uses the fixed official USDA NAIP ImageServer; overrides are not allowed"
            )

    @staticmethod
    def _geometry(request: AcquisitionRequest) -> tuple[dict[str, Any], str | None]:
        if request.aoi and isinstance(request.aoi.get("geometry"), dict):
            return validate_geojson_geometry(request.aoi["geometry"]), str(request.aoi.get("id") or "") or None
        if request.operation == "query_bbox":
            bbox = request.parameters.get("bbox")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise ProviderError("query_bbox requires bbox: [xmin, ymin, xmax, ymax]")
            return bbox_geojson(tuple(float(value) for value in bbox)), None
        geometry = request.parameters.get("geometry")
        if isinstance(geometry, dict):
            return validate_geojson_geometry(geometry), None
        raise ProviderError("USDA NAIP query_geometry requires a referenced AOI or geometry")

    @staticmethod
    def _sample_points(geometry: dict[str, Any], grid_size: int) -> list[list[float]]:
        geometry = validate_geojson_geometry(geometry)
        if geometry["type"] == "Point":
            x, y = geometry["coordinates"][:2]
            return [[float(x), float(y)]]
        if geometry["type"] not in {"Polygon", "MultiPolygon"}:
            raise ProviderError("USDA NAIP query_geometry requires Polygon or MultiPolygon geometry")
        if grid_size < 2 or grid_size > 15:
            raise ProviderError("USDA NAIP grid_size must be between 2 and 15")
        xmin, ymin, xmax, ymax = geometry_bounds(geometry)
        points: list[list[float]] = []
        for row in range(grid_size):
            latitude = ymin + ((row + 0.5) / grid_size) * (ymax - ymin)
            for column in range(grid_size):
                longitude = xmin + ((column + 0.5) / grid_size) * (xmax - xmin)
                if point_in_geojson_geometry(longitude, latitude, geometry):
                    points.append([longitude, latitude])
        if points:
            return points
        center_x = (xmin + xmax) / 2.0
        center_y = (ymin + ymax) / 2.0
        if point_in_geojson_geometry(center_x, center_y, geometry):
            return [[center_x, center_y]]
        coordinates = geometry["coordinates"]
        fallback = coordinates[0][0] if geometry["type"] == "Polygon" else coordinates[0][0][0]
        return [[float(fallback[0]), float(fallback[1])]]

    @staticmethod
    def _archive(request: AcquisitionRequest, payload: dict[str, Any], aoi_label: str) -> Path:
        body = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
        digest = hashlib.sha256(body).hexdigest()
        target = request.archive_root / request.provider / request.job_id / f"samples-{aoi_label}-{digest[:12]}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != body:
            raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        if not target.exists():
            target.write_bytes(body)
        return target

    @staticmethod
    def _raster_items(
        identifications: list[dict[str, Any]],
        sample_points: list[list[float]],
    ) -> list[dict[str, Any]]:
        items: dict[str, dict[str, Any]] = {}
        for index, identification in enumerate(identifications):
            catalog = identification.get("catalogItems") if isinstance(identification, dict) else None
            features = catalog.get("features") if isinstance(catalog, dict) else None
            if not isinstance(features, list):
                raise ProviderSchemaError("USDA NAIP identify response lacks catalogItems.features")
            sample_location = sample_points[index] if index < len(sample_points) else None
            for feature in features:
                attributes = feature.get("attributes") if isinstance(feature, dict) else None
                if not isinstance(attributes, dict) or "Category" not in attributes:
                    raise ProviderSchemaError("USDA NAIP catalog item lacks the Category attribute")
                try:
                    category = int(attributes.get("Category"))
                except (TypeError, ValueError):
                    category = None
                if category != 1:
                    continue
                name = str(attributes.get("Name") or "")
                # The USDA conus_naip mosaic can expose overview/pyramid rasters with
                # Category=1.  Those Ov_* records are service infrastructure rather
                # than source acquisition imagery and carry no useful NAIP provenance.
                if name.lower().startswith("ov_"):
                    continue
                raster_id = attributes.get("OBJECTID")
                key = str(raster_id) if raster_id is not None else json.dumps(attributes, sort_keys=True, default=str)
                item = items.setdefault(key, {
                    "raster_id": raster_id,
                    "attributes": dict(attributes),
                    "sample_locations": [],
                })
                if isinstance(sample_location, list) and len(sample_location) >= 2:
                    location = {"x": float(sample_location[0]), "y": float(sample_location[1]), "spatialReference": {"wkid": 4326}}
                    if location not in item["sample_locations"]:
                        item["sample_locations"].append(location)
        return list(items.values())

    @staticmethod
    def _provenance_values(raster_items: list[dict[str, Any]]) -> dict[str, list[Any]]:
        values: dict[str, list[Any]] = {key: [] for key in ("year_ts", "QQNAME", "QQDATE", "iDate_ts", "Name")}
        for item in raster_items:
            attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
            for key in values:
                value = attrs.get(key)
                if value not in (None, "") and value not in values[key]:
                    values[key].append(value)
        return values

    def describe_layer(self, request: AcquisitionRequest) -> AcquisitionResult:
        self._reject_overrides(request.parameters)
        parameters = dict(request.parameters)
        parameters["layer_url"] = NAIP_IMAGE_SERVICE
        request = AcquisitionRequest(
            request.job_id, request.provider, request.operation, parameters,
            request.archive_root, request.dry_run, request.aoi,
        )
        result = super().describe_layer(request)
        result.metadata.update({
            "authority": "USDA Farm Production and Conservation Business Center (FPAC-BC) / NAIP",
            "service_url": NAIP_IMAGE_SERVICE,
            "source_home": NAIP_HOME,
        })
        return result

    def _query_samples(self, request: AcquisitionRequest) -> AcquisitionResult:
        self._reject_overrides(request.parameters)
        geometry, aoi_id = self._geometry(request)
        grid_size = int(request.parameters.get("grid_size", 5))
        points = self._sample_points(geometry, grid_size)
        max_item_count = int(request.parameters.get("max_item_count", 100))
        metadata = {
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "service_url": NAIP_IMAGE_SERVICE,
            "authority": "USDA Farm Production and Conservation Business Center (FPAC-BC) / NAIP",
            "source_home": NAIP_HOME,
            "aoi_id": aoi_id,
            "grid_size": grid_size,
            "planned_identify_count": len(points),
            "max_item_count": max_item_count,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": (
                "The official conus_naip ImageServer advertises the latest NAIP. BookWorks uses ImageServer "
                "identify requests at deterministic points inside the authoritative parcel AOI, requests overlapping "
                "raster catalog items, filters Category=1 records locally, and rejects Ov_* overview/pyramid rasters. "
                "A run is complete only when at least one non-overview raster exposes acquisition provenance. This is "
                "current-imagery provenance only, not a historical NAIP catalog or crop interpretation."
            ),
        }
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would identify current USDA NAIP source-raster provenance at {len(points)} location(s){f' for {aoi_id}' if aoi_id else ''}",
                metadata=metadata,
            )

        identifications: list[dict[str, Any]] = []
        for longitude, latitude in points:
            point_geometry = {
                "x": float(longitude),
                "y": float(latitude),
                "spatialReference": {"wkid": 4326},
            }
            identifications.append(self.client.identify_image(
                NAIP_IMAGE_SERVICE,
                geometry=point_geometry,
                geometry_type="esriGeometryPoint",
                return_geometry=False,
                return_catalog_items=True,
                return_pixel_values=False,
                max_item_count=max_item_count,
            ))

        raster_items = self._raster_items(identifications, points)
        provenance = self._provenance_values(raster_items)
        payload = {
            "query": {
                "aoi_id": aoi_id,
                "grid_size": grid_size,
                "sample_method": "regular bounding-box cell-center grid filtered to the exact BookWorks AOI geometry",
                "operation": "ImageServer/identify",
                "return_geometry": False,
                "return_catalog_items": True,
                "return_pixel_values": False,
                "max_item_count": max_item_count,
                "primary_raster_filter": "Category == 1 and Name not prefixed Ov_ applied locally to returned catalogItems",
            },
            "sample_points": points,
            "identifications": identifications,
            "raster_items": raster_items,
            "provenance": provenance,
            "source": {
                "authority": "USDA Farm Production and Conservation Business Center (FPAC-BC) / NAIP",
                "image_service": NAIP_IMAGE_SERVICE,
            },
            "limitations": [
                "The conus_naip service advertises the latest NAIP; this acquisition is not a historical imagery catalog.",
                "Identify requests record source-raster provenance at finite locations inside the parcel and do not archive or interpret imagery pixels.",
                "Primary-raster filtering is applied locally using Category=1 and rejection of Ov_* overview/pyramid records.",
                "Acquisition metadata does not substitute for visual imagery review, survey, or field verification.",
            ],
        }
        artifact = self._archive(request, payload, aoi_id or "geometry")
        metadata.update({
            "identify_count": len(identifications),
            "raster_count": len(raster_items),
            "provenance": provenance,
        })
        has_acquisition_provenance = any(
            provenance[key] for key in ("year_ts", "QQNAME", "QQDATE", "iDate_ts")
        )
        if not raster_items:
            return AcquisitionResult(
                "partial",
                "USDA NAIP identify returned no usable non-overview Category=1 source-raster records at the parcel sample points",
                [artifact], metadata,
            )
        if not has_acquisition_provenance:
            return AcquisitionResult(
                "partial",
                f"Archived {len(raster_items)} USDA NAIP non-overview raster record(s), but acquisition provenance fields were empty",
                [artifact], metadata,
            )
        return AcquisitionResult(
            "completed",
            f"Archived USDA NAIP provenance for {len(raster_items)} primary source raster(s) from {len(identifications)} identify location(s)",
            [artifact], metadata,
        )

    query_geometry = _query_samples
    query_bbox = _query_samples
