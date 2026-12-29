#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from statistics import fmean
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError
from .spatial import bbox_geojson, geojson_to_esri_polygon, geometry_bounds, point_in_geojson_geometry, validate_geojson_geometry

EPQS_JSON = "https://epqs.nationalmap.gov/v1/json"
THREE_DEP_SERVICE = "https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer"
THREE_DEP_SAMPLES = f"{THREE_DEP_SERVICE}/getSamples"
THREE_DEP_STATS = f"{THREE_DEP_SERVICE}/computeStatisticsHistograms"
THREE_DEP_HOME = "https://www.usgs.gov/3d-elevation-program"
USER_AGENT = "BookWorks/3.3"
EARTH_RADIUS_METERS = 6_371_008.8


class USGSElevationPointClient:
    """Dependency-free client for The National Map Elevation Point Query Service."""

    def __init__(self, opener: Callable[..., Any] | None = None, timeout: int = 30) -> None:
        self._opener = opener or urlopen
        self.timeout = timeout
        self._prefer_image_service = False

    @staticmethod
    def _error_detail(exc: HTTPError) -> str | None:
        try:
            raw = exc.read()
        except Exception:
            return None
        if not raw:
            return None
        text = raw.decode("utf-8", "replace").strip()
        return text[:500] or None

    def _request_json(self, request: Request, *, label: str) -> dict[str, Any]:
        try:
            response = self._opener(request, timeout=self.timeout)
            try:
                raw = response.read()
                status = getattr(response, "status", 200)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            code = exc.code
            try:
                detail = self._error_detail(exc)
            finally:
                close = getattr(exc, "close", None)
                if close:
                    close()
            suffix = f": {detail}" if detail else ""
            raise ProviderError(
                f"{label} returned HTTP {code}{suffix}",
                retryable=code >= 500 or code in {408, 429},
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach {label}: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(
                f"{label} returned HTTP {status}",
                retryable=status >= 500 or status in {408, 429},
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError(f"{label} returned a non-JSON response", retryable=True) from exc
        if not isinstance(payload, dict):
            raise ProviderError(f"{label} response must be a JSON object")
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message") or "ArcGIS service error"
            code = error.get("code")
            raise ProviderError(
                f"{label} returned error {code}: {message}",
                retryable=isinstance(code, int) and (code >= 500 or code in {408, 429}),
            )
        return payload

    @staticmethod
    def _numeric_value(value: Any, *, label: str) -> float:
        if isinstance(value, str) and "," in value:
            value = value.split(",", 1)[0]
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ProviderError(f"{label} response is missing a numeric elevation value") from exc
        if not math.isfinite(numeric):
            raise ProviderError(f"{label} returned a non-finite elevation value")
        return numeric

    def _epqs_elevation(self, longitude: float, latitude: float) -> dict[str, Any]:
        params = {
            "x": f"{float(longitude):.12f}".rstrip("0").rstrip("."),
            "y": f"{float(latitude):.12f}".rstrip("0").rstrip("."),
            "wkid": 4326,
            "units": "Meters",
            "includeDate": "true",
        }
        request_url = f"{EPQS_JSON}?{urlencode(params)}"
        request = Request(request_url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        payload = self._request_json(request, label="USGS EPQS")
        payload["value"] = self._numeric_value(payload.get("value"), label="USGS EPQS")
        payload.setdefault("sourceEndpoint", EPQS_JSON)
        return payload

    def _image_service_elevation(self, longitude: float, latitude: float) -> dict[str, Any]:
        geometry = json.dumps(
            {
                "x": float(longitude),
                "y": float(latitude),
                "spatialReference": {"wkid": 4326},
            },
            separators=(",", ":"),
        )
        params = {
            "geometryType": "esriGeometryPoint",
            "geometry": geometry,
            "returnFirstValueOnly": "true",
            "outFields": "*",
            "f": "json",
        }
        request_url = f"{THREE_DEP_SAMPLES}?{urlencode(params)}"
        request = Request(request_url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        payload = self._request_json(request, label="USGS 3DEP ImageServer getSamples")
        samples = payload.get("samples")
        if not isinstance(samples, list) or not samples or not isinstance(samples[0], dict):
            raise ProviderError("USGS 3DEP ImageServer getSamples returned no elevation sample", retryable=True)
        sample = samples[0]
        numeric = self._numeric_value(sample.get("value"), label="USGS 3DEP ImageServer getSamples")
        attributes = sample.get("attributes") if isinstance(sample.get("attributes"), dict) else {}
        return {
            "value": numeric,
            "rasterId": sample.get("rasterId"),
            "resolution": sample.get("resolution"),
            "date": attributes.get("AcquisitionDate") or attributes.get("Cdate") or attributes.get("pubdate"),
            "sourceEndpoint": THREE_DEP_SAMPLES,
            "imageServiceSample": sample,
        }

    def elevation(self, longitude: float, latitude: float) -> dict[str, Any]:
        if self._prefer_image_service:
            return self._image_service_elevation(longitude, latitude)
        try:
            return self._epqs_elevation(longitude, latitude)
        except ProviderError as exc:
            if not exc.retryable:
                raise
            self._prefer_image_service = True
            try:
                return self._image_service_elevation(longitude, latitude)
            except ProviderError as fallback_exc:
                raise ProviderError(
                    f"{exc}; fallback failed: {fallback_exc}",
                    retryable=exc.retryable or fallback_exc.retryable,
                ) from fallback_exc


class USGS3DEPImageStatisticsClient:
    """Parcel-scale statistics from the current USGS 3DEP ImageServer."""

    def __init__(self, opener: Callable[..., Any] | None = None, timeout: int = 90) -> None:
        self._opener = opener or urlopen
        self.timeout = timeout

    def _request_json(self, request_url: str, *, label: str) -> dict[str, Any]:
        request = Request(request_url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            response = self._opener(request, timeout=self.timeout)
            try:
                raw = response.read()
                status = getattr(response, "status", 200)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            code = exc.code
            try:
                detail = USGSElevationPointClient._error_detail(exc)
            finally:
                close = getattr(exc, "close", None)
                if close:
                    close()
            suffix = f": {detail}" if detail else ""
            raise ProviderError(
                f"{label} returned HTTP {code}{suffix}",
                retryable=code >= 500 or code in {408, 429},
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach {label}: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(
                f"{label} returned HTTP {status}",
                retryable=status >= 500 or status in {408, 429},
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError(f"{label} returned a non-JSON response", retryable=True) from exc
        if not isinstance(payload, dict):
            raise ProviderError(f"{label} response must be a JSON object", retryable=True)
        if isinstance(payload.get("error"), dict):
            error = payload["error"]
            code = error.get("code")
            message = error.get("message") or "ArcGIS service error"
            raise ProviderError(
                f"{label} returned error {code}: {message}",
                retryable=isinstance(code, int) and (code >= 500 or code in {408, 429}),
            )
        return payload

    def statistics(
        self,
        geometry: dict[str, Any],
        *,
        pixel_size_m: float = 10.0,
        rendering_rule: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "geometry": json.dumps(geojson_to_esri_polygon(geometry), separators=(",", ":")),
            "geometryType": "esriGeometryPolygon",
            "pixelSize": f"{float(pixel_size_m):g},{float(pixel_size_m):g}",
            "f": "json",
        }
        if rendering_rule:
            params["renderingRule"] = json.dumps({"rasterFunction": rendering_rule}, separators=(",", ":"))
        request_url = f"{THREE_DEP_STATS}?{urlencode(params)}"
        payload = self._request_json(request_url, label="USGS 3DEP ImageServer polygon statistics")
        statistics = payload.get("statistics")
        if not isinstance(statistics, list) or not statistics or not isinstance(statistics[0], dict):
            raise ProviderError("USGS 3DEP ImageServer polygon statistics response is missing statistics", retryable=True)
        return {
            "statistics": statistics[0],
            "response": payload,
            "response_url": request_url,
            "pixel_size_m": float(pixel_size_m),
            "rendering_rule": rendering_rule,
        }


class USGS3DEPProvider(AcquisitionProvider):
    """Acquire parcel-scale 3DEP elevation samples and derived relief/slope screening."""

    name = "usgs-3dep"
    version = "3"
    supported_operations = ("query_geometry", "query_bbox", "query_point")

    def __init__(
        self,
        client: USGSElevationPointClient | None = None,
        image_stats_client: USGS3DEPImageStatisticsClient | None = None,
    ) -> None:
        self.client = client or USGSElevationPointClient()
        self.image_stats_client = image_stats_client or USGS3DEPImageStatisticsClient()

    @staticmethod
    def _geometry(request: AcquisitionRequest) -> tuple[dict[str, Any], str | None]:
        if request.aoi:
            geometry = request.aoi.get("geometry")
            if isinstance(geometry, dict):
                return validate_geojson_geometry(geometry), str(request.aoi.get("id") or "") or None
        if request.operation == "query_bbox":
            bbox = request.parameters.get("bbox")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise ProviderError("query_bbox requires bbox: [xmin, ymin, xmax, ymax]")
            return bbox_geojson(tuple(float(value) for value in bbox)), None
        if request.operation == "query_point":
            point = request.parameters.get("point")
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                raise ProviderError("query_point requires point: [longitude, latitude]")
            return validate_geojson_geometry({"type": "Point", "coordinates": [float(point[0]), float(point[1])]}), None
        geometry = request.parameters.get("geometry")
        if isinstance(geometry, dict):
            return validate_geojson_geometry(geometry), None
        raise ProviderError("USGS 3DEP query_geometry requires a referenced AOI or geometry")

    @staticmethod
    def _grid_points(geometry: dict[str, Any], grid_size: int) -> list[dict[str, Any]]:
        geometry = validate_geojson_geometry(geometry)
        if geometry["type"] == "Point":
            x, y = geometry["coordinates"][:2]
            return [{"row": 0, "column": 0, "longitude": float(x), "latitude": float(y)}]
        if grid_size < 2 or grid_size > 15:
            raise ProviderError("USGS 3DEP grid_size must be between 2 and 15")
        xmin, ymin, xmax, ymax = geometry_bounds(geometry)
        points: list[dict[str, Any]] = []
        for row in range(grid_size):
            latitude = ymin + ((row + 0.5) / grid_size) * (ymax - ymin)
            for column in range(grid_size):
                longitude = xmin + ((column + 0.5) / grid_size) * (xmax - xmin)
                if point_in_geojson_geometry(longitude, latitude, geometry):
                    points.append({
                        "row": row,
                        "column": column,
                        "longitude": longitude,
                        "latitude": latitude,
                    })
        if points:
            return points
        # Very small or unusually shaped polygons can miss all grid-cell centers.
        center_x = (xmin + xmax) / 2.0
        center_y = (ymin + ymax) / 2.0
        if point_in_geojson_geometry(center_x, center_y, geometry):
            return [{"row": 0, "column": 0, "longitude": center_x, "latitude": center_y}]
        coordinates = geometry["coordinates"]
        if geometry["type"] == "Polygon":
            fallback = coordinates[0][0]
        else:
            fallback = coordinates[0][0][0]
        return [{"row": 0, "column": 0, "longitude": float(fallback[0]), "latitude": float(fallback[1])}]

    @staticmethod
    def _distance_meters(a: dict[str, Any], b: dict[str, Any]) -> float:
        lon1 = math.radians(float(a["longitude"]))
        lat1 = math.radians(float(a["latitude"]))
        lon2 = math.radians(float(b["longitude"]))
        lat2 = math.radians(float(b["latitude"]))
        dlon = lon2 - lon1
        dlat = lat2 - lat1
        h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        return 2 * EARTH_RADIUS_METERS * math.asin(min(1.0, math.sqrt(h)))

    @classmethod
    def _summary(cls, samples: list[dict[str, Any]]) -> dict[str, Any]:
        if not samples:
            raise ProviderError("USGS 3DEP returned no usable elevation samples")
        elevations = [float(sample["elevation_meters"]) for sample in samples]
        indexed = {(int(sample["row"]), int(sample["column"])): sample for sample in samples}
        slopes: list[float] = []
        for (row, column), sample in indexed.items():
            for neighbor_key in ((row, column + 1), (row + 1, column)):
                neighbor = indexed.get(neighbor_key)
                if neighbor is None:
                    continue
                distance = cls._distance_meters(sample, neighbor)
                if distance <= 0:
                    continue
                rise = abs(float(neighbor["elevation_meters"]) - float(sample["elevation_meters"]))
                slopes.append(math.degrees(math.atan2(rise, distance)))
        minimum = min(samples, key=lambda sample: float(sample["elevation_meters"]))
        maximum = max(samples, key=lambda sample: float(sample["elevation_meters"]))
        summary: dict[str, Any] = {
            "sample_count": len(samples),
            "elevation_meters": {
                "minimum": min(elevations),
                "maximum": max(elevations),
                "mean": fmean(elevations),
                "range": max(elevations) - min(elevations),
            },
            "elevation_feet": {
                "minimum": min(elevations) * 3.280839895013123,
                "maximum": max(elevations) * 3.280839895013123,
                "mean": fmean(elevations) * 3.280839895013123,
                "range": (max(elevations) - min(elevations)) * 3.280839895013123,
            },
            "lowest_sample": {
                "longitude": minimum["longitude"],
                "latitude": minimum["latitude"],
                "elevation_meters": minimum["elevation_meters"],
            },
            "highest_sample": {
                "longitude": maximum["longitude"],
                "latitude": maximum["latitude"],
                "elevation_meters": maximum["elevation_meters"],
            },
            "derived_adjacent_sample_slope_degrees": {
                "segment_count": len(slopes),
                "mean": fmean(slopes) if slopes else None,
                "maximum": max(slopes) if slopes else None,
            },
        }
        return summary

    @staticmethod
    def _archive(request: AcquisitionRequest, payload: dict[str, Any], aoi_label: str) -> Path:
        body = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
        digest = hashlib.sha256(body).hexdigest()
        target = request.archive_root / request.provider / request.job_id / f"terrain-samples-{aoi_label}-{digest[:12]}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != body:
            raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        if not target.exists():
            target.write_bytes(body)
        return target

    def _query(self, request: AcquisitionRequest) -> AcquisitionResult:
        geometry, aoi_id = self._geometry(request)
        grid_size = int(request.parameters.get("grid_size", 5))
        points = self._grid_points(geometry, grid_size)
        bounds = list(geometry_bounds(geometry))
        metadata = {
            "authority": "U.S. Geological Survey (USGS) 3D Elevation Program (3DEP)",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "epqs_url": EPQS_JSON,
            "elevation_service_url": THREE_DEP_SERVICE,
            "elevation_samples_url": THREE_DEP_SAMPLES,
            "elevation_statistics_url": THREE_DEP_STATS,
            "source_home": THREE_DEP_HOME,
            "aoi_id": aoi_id,
            "bounds": bounds,
            "grid_size": grid_size if geometry["type"] != "Point" else 1,
            "planned_sample_count": len(points),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": (
                "EPQS values are interpolated from the 3DEP dynamic elevation service. BookWorks derives only broad "
                "parcel-scale relief and adjacent-sample slope screening from this finite sample grid; it does not "
                "substitute those summaries for a survey, grading plan, drainage study, or full-resolution DEM analysis."
            ),
        }
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would sample {len(points)} USGS 3DEP elevation point(s){f' for {aoi_id}' if aoi_id else ''}",
                metadata=metadata,
            )
        samples: list[dict[str, Any]] = []
        point_error: ProviderError | None = None
        try:
            for point in points:
                response = self.client.elevation(point["longitude"], point["latitude"])
                samples.append({
                    **point,
                    "elevation_meters": float(response["value"]),
                    "raster_id": response.get("rasterId"),
                    "resolution": response.get("resolution"),
                    "source_date": response.get("date") or response.get("dataSourceDate"),
                    "response": response,
                })
        except ProviderError as exc:
            point_error = exc

        if point_error is None:
            summary = self._summary(samples)
            payload = {
                "query": {
                    "aoi_id": aoi_id,
                    "bounds": bounds,
                    "grid_size": metadata["grid_size"],
                    "sample_method": "regular bounding-box cell-center grid filtered to the exact BookWorks AOI geometry",
                },
                "samples": samples,
                "summary": summary,
                "source": {
                    "authority": "U.S. Geological Survey (USGS) 3D Elevation Program (3DEP)",
                    "epqs": EPQS_JSON,
                    "dynamic_elevation_service": THREE_DEP_SERVICE,
                    "image_service_samples": THREE_DEP_SAMPLES,
                    "image_service_statistics": THREE_DEP_STATS,
                },
                "limitations": [
                    "Elevation values are point samples interpolated from the 3DEP dynamic elevation service.",
                    "Derived slope values are calculated only between adjacent sampled grid points and are not raster-cell slope.",
                    "The sampled lowest point is not asserted to be the parcel's true absolute low point or a drainage outlet.",
                ],
            }
            artifact = self._archive(request, payload, aoi_id or "geometry")
            metadata.update({"sample_count": len(samples), "terrain_summary": summary, "analysis_method": "point-grid"})
            return AcquisitionResult(
                "completed",
                f"Archived {len(samples)} USGS 3DEP elevation sample(s)",
                [artifact],
                metadata,
            )

        if geometry["type"] == "Point" or not point_error.retryable:
            raise point_error

        try:
            elevation_result = self.image_stats_client.statistics(geometry, pixel_size_m=10.0)
            slope_result = self.image_stats_client.statistics(geometry, pixel_size_m=10.0, rendering_rule="Slope Degrees")
        except ProviderError as image_error:
            raise ProviderError(
                f"{point_error}; polygon-statistics fallback failed: {image_error}",
                retryable=point_error.retryable or image_error.retryable,
            ) from image_error

        elevation_stats = elevation_result["statistics"]
        slope_stats = slope_result["statistics"]
        try:
            minimum = float(elevation_stats["min"])
            maximum = float(elevation_stats["max"])
            mean = float(elevation_stats["mean"])
            cell_count = int(elevation_stats.get("count") or 0)
            slope_mean = float(slope_stats["mean"])
            slope_maximum = float(slope_stats["max"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError("USGS 3DEP polygon-statistics fallback returned incomplete statistics", retryable=True) from exc
        summary = {
            "sample_count": cell_count,
            "elevation_meters": {
                "minimum": minimum,
                "maximum": maximum,
                "mean": mean,
                "range": maximum - minimum,
            },
            "elevation_feet": {
                "minimum": minimum * 3.280839895013123,
                "maximum": maximum * 3.280839895013123,
                "mean": mean * 3.280839895013123,
                "range": (maximum - minimum) * 3.280839895013123,
            },
            "lowest_sample": None,
            "highest_sample": None,
            "derived_adjacent_sample_slope_degrees": {
                "segment_count": None,
                "mean": slope_mean,
                "maximum": slope_maximum,
            },
            "analysis_method": "3dep-image-service-polygon-statistics",
            "analysis_pixel_size_m": 10.0,
        }
        payload = {
            "query": {
                "aoi_id": aoi_id,
                "bounds": bounds,
                "sample_method": "exact AOI polygon statistics from the current 3DEP ImageServer at 10 m analysis resolution",
                "fallback_from": str(point_error),
            },
            "samples": [],
            "summary": summary,
            "image_service_statistics": {
                "elevation": elevation_result,
                "slope_degrees": slope_result,
            },
            "source": {
                "authority": "U.S. Geological Survey (USGS) 3D Elevation Program (3DEP)",
                "dynamic_elevation_service": THREE_DEP_SERVICE,
                "image_service_statistics": THREE_DEP_STATS,
            },
            "limitations": [
                "Polygon statistics are computed by the current USGS 3DEP ImageServer at a requested 10 m analysis resolution.",
                "Slope statistics use the service's Slope Degrees raster function and are screening-level terrain evidence, not an engineering survey or grading analysis.",
                "No point is asserted to be the parcel's true absolute low point or a drainage outlet when polygon-statistics fallback is used.",
            ],
        }
        artifact = self._archive(request, payload, aoi_id or "geometry")
        metadata.update({
            "sample_count": cell_count,
            "terrain_summary": summary,
            "analysis_method": "3dep-image-service-polygon-statistics",
            "fallback_from": str(point_error),
        })
        return AcquisitionResult(
            "completed",
            f"Archived USGS 3DEP parcel statistics from {cell_count} raster cell(s)",
            [artifact],
            metadata,
        )

    query_geometry = _query
    query_bbox = _query
    query_point = _query
