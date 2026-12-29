#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .spatial import (
    bbox_geojson,
    esri_feature_intersects_geojson,
    esri_geometry_to_geojson,
    geojson_to_esri_geometry,
    geometry_bounds,
    geometry_sha256,
    validate_geojson_geometry,
)

USER_AGENT = "BookWorks/3.3"
ARCGIS_ITEM_URL = "https://www.arcgis.com/sharing/rest/content/items/{item_id}"


class ArcGISRESTClient:
    """Small dependency-free ArcGIS REST client used by public-data providers."""

    def __init__(self, opener: Callable[..., Any] | None = None, timeout: int = 30) -> None:
        self._opener = opener or urlopen
        self.timeout = timeout

    def _get_json(self, url: str, params: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
        query = urlencode({k: v for k, v in (params or {}).items() if v is not None})
        request_url = f"{url}?{query}" if query else url
        req = Request(request_url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            response = self._opener(req, timeout=self.timeout)
            try:
                body = response.read()
                status = getattr(response, "status", 200)
                final_url = response.geturl() if hasattr(response, "geturl") else request_url
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            raise ProviderError(
                f"ArcGIS REST returned HTTP {exc.code}",
                retryable=exc.code >= 500 or exc.code in {408, 429},
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach ArcGIS REST service: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(f"ArcGIS REST returned HTTP {status}", retryable=status >= 500)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderSchemaError("ArcGIS REST returned a non-JSON response") from exc
        if not isinstance(payload, dict):
            raise ProviderSchemaError("ArcGIS REST response must be a JSON object")
        if payload.get("error"):
            error = payload["error"]
            message = error.get("message") if isinstance(error, dict) else str(error)
            if isinstance(error, dict):
                details = error.get("details")
                if isinstance(details, list):
                    detail_text = "; ".join(str(item) for item in details if item not in (None, ""))
                    if detail_text:
                        message = f"{message}: {detail_text}"
            raise ProviderError(f"ArcGIS REST error: {message}")
        return payload, final_url

    def get_item(self, item_id: str) -> dict[str, Any]:
        payload, _ = self._get_json(ARCGIS_ITEM_URL.format(item_id=item_id), {"f": "json"})
        return payload

    def get_item_data(self, item_id: str) -> dict[str, Any]:
        payload, _ = self._get_json(f"{ARCGIS_ITEM_URL.format(item_id=item_id)}/data", {"f": "json"})
        return payload

    def resolve_item_layer(self, item_id: str, layer: int = 0) -> tuple[str, dict[str, Any]]:
        payload = self.get_item(item_id)
        service_url = payload.get("url")
        if not isinstance(service_url, str) or not service_url.startswith("https://"):
            raise ProviderError(f"ArcGIS item {item_id!r} does not expose a public HTTPS service URL")
        return f"{service_url.rstrip('/')}/{int(layer)}", payload

    def describe_layer(self, layer_url: str) -> dict[str, Any]:
        payload, _ = self._get_json(layer_url, {"f": "json"})
        return payload

    def get_samples(
        self,
        image_service_url: str,
        *,
        geometry: dict[str, Any],
        geometry_type: str,
        out_fields: str = "*",
        mosaic_rule: dict[str, Any] | None = None,
        return_first_value_only: bool = False,
        sample_count: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "f": "json",
            "geometry": json.dumps(geometry, separators=(",", ":")),
            "geometryType": geometry_type,
            "outFields": out_fields,
            "returnFirstValueOnly": "true" if return_first_value_only else "false",
        }
        if mosaic_rule is not None:
            params["mosaicRule"] = json.dumps(mosaic_rule, separators=(",", ":"))
        if sample_count is not None:
            if sample_count < 1 or sample_count > 1000:
                raise ProviderError("ArcGIS getSamples sample_count must be between 1 and 1000")
            params["sampleCount"] = int(sample_count)
        payload, _ = self._get_json(f"{image_service_url.rstrip('/')}/getSamples", params)
        samples = payload.get("samples")
        if not isinstance(samples, list):
            raise ProviderSchemaError("ArcGIS getSamples response is missing a samples array")
        return payload

    def identify_image(
        self,
        image_service_url: str,
        *,
        geometry: dict[str, Any],
        geometry_type: str = "esriGeometryPoint",
        mosaic_rule: dict[str, Any] | None = None,
        return_geometry: bool = False,
        return_catalog_items: bool = True,
        return_pixel_values: bool = False,
        max_item_count: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "f": "json",
            "geometry": json.dumps(geometry, separators=(",", ":")),
            "geometryType": geometry_type,
            "returnGeometry": "true" if return_geometry else "false",
            "returnCatalogItems": "true" if return_catalog_items else "false",
            "returnPixelValues": "true" if return_pixel_values else "false",
        }
        if mosaic_rule is not None:
            params["mosaicRule"] = json.dumps(mosaic_rule, separators=(",", ":"))
        if max_item_count is not None:
            if max_item_count < 1 or max_item_count > 1000:
                raise ProviderError("ArcGIS identify max_item_count must be between 1 and 1000")
            params["maxItemCount"] = int(max_item_count)
        payload, _ = self._get_json(f"{image_service_url.rstrip('/')}/identify", params)
        return payload

    def query_features(
        self,
        layer_url: str,
        *,
        where: str = "1=1",
        out_fields: str = "*",
        return_geometry: bool = True,
        out_sr: int = 4326,
        geometry: dict[str, Any] | None = None,
        geometry_type: str | None = None,
        spatial_rel: str = "esriSpatialRelIntersects",
        distance: float | None = None,
        units: str | None = None,
        page_size: int = 1000,
        paginate: bool = True,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if page_size < 1 or page_size > 10000:
            raise ProviderError("ArcGIS page_size must be between 1 and 10000")
        offset = 0
        features: list[dict[str, Any]] = []
        pages: list[dict[str, Any]] = []
        while True:
            params: dict[str, Any] = {
                "f": "json",
                "where": where,
                "outFields": out_fields,
                "returnGeometry": "true" if return_geometry else "false",
                "outSR": out_sr,
            }
            if paginate:
                params["resultOffset"] = offset
                params["resultRecordCount"] = page_size
            if geometry is not None:
                params.update({
                    "geometry": json.dumps(geometry, separators=(",", ":")),
                    "geometryType": geometry_type or "esriGeometryEnvelope",
                    "spatialRel": spatial_rel,
                    "inSR": out_sr,
                })
                if distance is not None:
                    params["distance"] = distance
                if units is not None:
                    params["units"] = units
            page, _ = self._get_json(f"{layer_url.rstrip('/')}/query", params)
            page_features = page.get("features")
            if not isinstance(page_features, list):
                raise ProviderSchemaError("ArcGIS query response is missing a features array")
            if not all(isinstance(item, dict) for item in page_features):
                raise ProviderSchemaError("ArcGIS query features must be JSON objects")
            pages.append(page)
            features.extend(page_features)
            exceeded = bool(page.get("exceededTransferLimit"))
            if not paginate:
                if exceeded:
                    raise ProviderError(
                        "ArcGIS query exceeded the transfer limit while pagination is disabled"
                    )
                break
            if not exceeded or not page_features:
                break
            offset += len(page_features)
        return features, pages


class ArcGISFeatureServiceProvider(AcquisitionProvider):
    """Generic provider for configured public ArcGIS feature layers."""

    name = "arcgis-rest"
    version = "2"
    supported_operations = (
        "describe_layer",
        "query_geometry",
        "query_bbox",
        "query_point",
        "query_radius",
        "download_features",
    )

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        self.client = client or ArcGISRESTClient()

    @staticmethod
    def _layer_url(parameters: dict[str, Any], client: ArcGISRESTClient) -> tuple[str, dict[str, Any]]:
        layer_url = parameters.get("layer_url")
        if isinstance(layer_url, str) and layer_url.startswith("https://"):
            return layer_url.rstrip("/"), {}
        item_id = parameters.get("item_id")
        if isinstance(item_id, str) and item_id.strip():
            return client.resolve_item_layer(item_id.strip(), int(parameters.get("layer", 0)))
        raise ProviderError("ArcGIS provider requires layer_url or item_id")

    @staticmethod
    def _archive(request: AcquisitionRequest, payload: dict[str, Any], stem: str) -> Path:
        body = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
        digest = hashlib.sha256(body).hexdigest()
        target = request.archive_root / request.provider / request.job_id / f"{stem}-{digest[:12]}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != body:
            raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        if not target.exists():
            target.write_bytes(body)
        return target

    @staticmethod
    def _query_geometry(request: AcquisitionRequest) -> tuple[dict[str, Any] | None, str | None]:
        if request.aoi:
            geometry = request.aoi.get("geometry")
            if isinstance(geometry, dict):
                return geojson_to_esri_geometry(geometry)
        if request.operation == "query_bbox":
            bbox = request.parameters.get("bbox")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise ProviderError("query_bbox requires bbox: [xmin, ymin, xmax, ymax]")
            geometry = bbox_geojson(tuple(float(v) for v in bbox))
            bounds = geometry_bounds(geometry)
            return {
                "xmin": bounds[0], "ymin": bounds[1], "xmax": bounds[2], "ymax": bounds[3],
                "spatialReference": {"wkid": 4326},
            }, "esriGeometryEnvelope"
        if request.operation in {"query_point", "query_radius"}:
            point = request.parameters.get("point")
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                raise ProviderError(f"{request.operation} requires point: [longitude, latitude]")
            return {"x": float(point[0]), "y": float(point[1]), "spatialReference": {"wkid": 4326}}, "esriGeometryPoint"
        geometry = request.parameters.get("geometry")
        if isinstance(geometry, dict):
            return geojson_to_esri_geometry(geometry)
        return None, None

    def describe_layer(self, request: AcquisitionRequest) -> AcquisitionResult:
        if request.dry_run and not request.parameters.get("layer_url"):
            item_id = request.parameters.get("item_id")
            if not isinstance(item_id, str) or not item_id.strip():
                raise ProviderError("ArcGIS provider requires layer_url or item_id")
            metadata = {
                "provider": self.name,
                "provider_version": self.version,
                "item_id": item_id.strip(),
                "layer": int(request.parameters.get("layer", 0)),
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
            }
            return AcquisitionResult("completed", f"Would resolve and describe ArcGIS item {item_id.strip()}", metadata=metadata)
        layer_url, item = self._layer_url(request.parameters, self.client)
        metadata = {
            "provider": self.name,
            "provider_version": self.version,
            "layer_url": layer_url,
            "item": {k: item.get(k) for k in ("id", "title", "owner", "modified") if item.get(k) is not None},
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        }
        if request.dry_run:
            return AcquisitionResult("completed", f"Would describe ArcGIS layer {layer_url}", metadata=metadata)
        description = self.client.describe_layer(layer_url)
        artifact = self._archive(request, description, "layer")
        metadata["layer_name"] = description.get("name")
        metadata["geometry_type"] = description.get("geometryType")
        return AcquisitionResult("completed", f"Archived ArcGIS layer metadata for {layer_url}", [artifact], metadata)

    def _query(self, request: AcquisitionRequest) -> AcquisitionResult:
        if request.dry_run and not request.parameters.get("layer_url"):
            item_id = request.parameters.get("item_id")
            if not isinstance(item_id, str) or not item_id.strip():
                raise ProviderError("ArcGIS provider requires layer_url or item_id")
            # Validate spatial inputs without resolving the ArcGIS Online item. A
            # dry run must remain side-effect and network free.
            self._query_geometry(request)
            metadata = {
                "provider": self.name,
                "provider_version": self.version,
                "operation": request.operation,
                "item_id": item_id.strip(),
                "layer": int(request.parameters.get("layer", 0)),
                "where": str(request.parameters.get("where") or "1=1"),
                "out_fields": str(request.parameters.get("out_fields") or "*"),
                "aoi_id": request.aoi.get("id") if request.aoi else None,
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
            }
            return AcquisitionResult("completed", f"Would resolve and query ArcGIS item {item_id.strip()}", metadata=metadata)
        layer_url, item = self._layer_url(request.parameters, self.client)
        geometry, geometry_type = self._query_geometry(request)
        exact_aoi_geometry = request.aoi.get("geometry") if request.aoi and isinstance(request.aoi.get("geometry"), dict) else None
        remote_geometry_mode = str(request.parameters.get("remote_geometry_mode") or "exact").lower()
        if remote_geometry_mode not in {"exact", "bbox"}:
            raise ProviderError("remote_geometry_mode must be exact or bbox")
        if remote_geometry_mode == "bbox" and exact_aoi_geometry is not None:
            xmin, ymin, xmax, ymax = geometry_bounds(exact_aoi_geometry)
            geometry = {
                "xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax,
                "spatialReference": {"wkid": 4326},
            }
            geometry_type = "esriGeometryEnvelope"
        clip_to_aoi = bool(request.parameters.get("clip_to_aoi"))
        if clip_to_aoi and exact_aoi_geometry is None:
            raise ProviderError("clip_to_aoi requires an AOI geometry")
        where = str(request.parameters.get("where") or "1=1")
        out_fields = str(request.parameters.get("out_fields") or "*")
        page_size = int(request.parameters.get("page_size", 1000))
        paginate = request.parameters.get("paginate", True)
        if not isinstance(paginate, bool):
            raise ProviderError("paginate must be a boolean")
        distance = None
        units = None
        if request.operation == "query_radius":
            if request.parameters.get("radius") is None:
                raise ProviderError("query_radius requires radius")
            distance = float(request.parameters["radius"])
            if distance < 0:
                raise ProviderError("query_radius radius must be non-negative")
            unit_name = str(request.parameters.get("units") or "meters").lower()
            unit_map = {
                "meters": "esriSRUnit_Meter", "meter": "esriSRUnit_Meter",
                "feet": "esriSRUnit_Foot", "foot": "esriSRUnit_Foot",
                "miles": "esriSRUnit_StatuteMile", "mile": "esriSRUnit_StatuteMile",
                "kilometers": "esriSRUnit_Kilometer", "kilometer": "esriSRUnit_Kilometer",
            }
            if unit_name not in unit_map:
                raise ProviderError("query_radius units must be meters, feet, miles, or kilometers")
            units = unit_map[unit_name]
        metadata = {
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "layer_url": layer_url,
            "where": where,
            "out_fields": out_fields,
            "aoi_id": request.aoi.get("id") if request.aoi else None,
            "remote_geometry_mode": remote_geometry_mode,
            "clip_to_aoi": clip_to_aoi,
            "paginate": paginate,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "item": {k: item.get(k) for k in ("id", "title", "owner", "modified") if item.get(k) is not None},
        }
        if request.dry_run:
            return AcquisitionResult("completed", f"Would query ArcGIS layer {layer_url}", metadata=metadata)
        features, pages = self.client.query_features(
            layer_url,
            where=where,
            out_fields=out_fields,
            geometry=geometry,
            geometry_type=geometry_type,
            distance=distance,
            units=units,
            page_size=page_size,
            paginate=paginate,
        )
        selected_features = features
        selection = None
        if clip_to_aoi:
            # A feature without readable geometry would be clipped away and reported as "none".
            if any(
                not isinstance(feature.get("geometry"), dict)
                or not any(key in feature["geometry"] for key in ("x", "paths", "rings"))
                for feature in features
            ):
                raise ProviderSchemaError("ArcGIS features lack the point, path or ring geometry needed for clipping")
            selected_features = [
                feature for feature in features
                if esri_feature_intersects_geojson(feature.get("geometry"), exact_aoi_geometry)
            ]
            selection = {
                "method": "ArcGIS envelope candidate query clipped locally to the exact referenced AOI geometry",
                "feature_count": len(selected_features),
                "features": selected_features,
            }
        payload = {
            "source": {"layer_url": layer_url, "item": item},
            "query": {
                "where": where, "out_fields": out_fields, "geometry": geometry,
                "geometry_type": geometry_type, "remote_geometry_mode": remote_geometry_mode,
            },
            "features": features,
            "page_count": len(pages),
        }
        if selection is not None:
            payload["selection"] = selection
        artifact = self._archive(request, payload, "features")
        metadata.update({
            "feature_count": len(selected_features),
            "candidate_feature_count": len(features),
            "page_count": len(pages),
        })
        if request.parameters.get("require_single_feature") and len(selected_features) != 1:
            return AcquisitionResult(
                "partial",
                f"Expected exactly one ArcGIS feature but received {len(selected_features)}",
                [artifact],
                metadata,
            )
        aois: list[dict[str, Any]] = []
        if request.parameters.get("create_aoi") and len(selected_features) == 1:
            geojson = esri_geometry_to_geojson(selected_features[0].get("geometry"))
            attributes = selected_features[0].get("attributes") if isinstance(selected_features[0].get("attributes"), dict) else {}
            source_feature_id = request.parameters.get("source_feature_id")
            if source_feature_id is None:
                for key in ("OBJECTID", "OBJECTID_1", "ObjectId", "objectid", "FID"):
                    if key in attributes:
                        source_feature_id = attributes[key]
                        break
            aoi_id = str(request.parameters.get("output_aoi_id") or (request.parameters.get("aoi_id") if not request.aoi else None) or f"aoi-{request.job_id}")
            aois.append({
                "id": aoi_id,
                "title": str(request.parameters.get("aoi_title") or aoi_id),
                "geometry": geojson,
                "crs": {"wkid": 4326, "name": "WGS 84"},
                "source_url": layer_url,
                "source_layer": layer_url,
                "source_feature_id": str(source_feature_id) if source_feature_id is not None else None,
                "geometry_sha256": geometry_sha256(geojson),
            })
        return AcquisitionResult(
            "completed",
            (
                f"Archived {len(selected_features)} selected ArcGIS feature(s) from {layer_url}"
                if clip_to_aoi else f"Archived {len(selected_features)} ArcGIS feature(s) from {layer_url}"
            ),
            [artifact],
            metadata,
            aois=aois,
        )

    query_geometry = _query
    query_bbox = _query
    query_point = _query
    query_radius = _query
    download_features = _query
