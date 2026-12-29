#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import csv
import hashlib
import io
import json
import math
import time
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .spatial import bbox_geojson, geojson_to_esri_polygon, validate_geojson_geometry

CDL_STAT_URL = "https://nassgeodata.gmu.edu/axis2/services/CDLService/GetCDLStat"
CDL_IMAGE_SERVICE = "https://pdi.scinet.usda.gov/image/rest/services/CDL_WM/ImageServer"
CDL_IMAGE_STATS_URL = f"{CDL_IMAGE_SERVICE}/computeStatisticsHistograms"
CDL_IMAGE_SAMPLES_URL = f"{CDL_IMAGE_SERVICE}/getSamples"
CDL_IMAGE_RAT_URL = f"{CDL_IMAGE_SERVICE}/rasterAttributeTable"
CDL_HOME = "https://www.nass.usda.gov/Research_and_Science/Cropland/"
USER_AGENT = "BookWorks/3.3"
MIN_NATIONAL_YEAR = 2008
MAX_IMPLEMENTED_YEAR = 2025


def wgs84_to_epsg5070(longitude: float, latitude: float) -> tuple[float, float]:
    """Project WGS84 lon/lat to NAD83 / Conus Albers (EPSG:5070).

    The CropScape web-processing service requires its point/polygon coordinates
    in the USA Contiguous Albers Equal Area Conic / USGS projection.  EPSG:5070
    uses the GRS80 ellipsoid with standard parallels 29.5 and 45.5 degrees,
    latitude of origin 23 degrees, and central meridian -96 degrees.
    """
    lon = float(longitude)
    lat = float(latitude)
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ProviderError("CDL coordinates must be valid WGS84 longitude/latitude values")

    a = 6_378_137.0
    inv_f = 298.257222101
    f = 1.0 / inv_f
    e2 = 2.0 * f - f * f
    e = math.sqrt(e2)
    phi1 = math.radians(29.5)
    phi2 = math.radians(45.5)
    phi0 = math.radians(23.0)
    lam0 = math.radians(-96.0)

    def m(phi: float) -> float:
        sin_phi = math.sin(phi)
        return math.cos(phi) / math.sqrt(1.0 - e2 * sin_phi * sin_phi)

    def q(phi: float) -> float:
        sin_phi = math.sin(phi)
        denom = 1.0 - e2 * sin_phi * sin_phi
        return (1.0 - e2) * (
            sin_phi / denom
            - (1.0 / (2.0 * e)) * math.log((1.0 - e * sin_phi) / (1.0 + e * sin_phi))
        )

    m1, m2 = m(phi1), m(phi2)
    q1, q2, q0 = q(phi1), q(phi2), q(phi0)
    n = (m1 * m1 - m2 * m2) / (q2 - q1)
    c = m1 * m1 + n * q1
    rho0 = a * math.sqrt(c - n * q0) / n

    phi = math.radians(lat)
    rho = a * math.sqrt(c - n * q(phi)) / n
    theta = n * (math.radians(lon) - lam0)
    return rho * math.sin(theta), rho0 - rho * math.cos(theta)


def _ring_points(ring: list[list[float]]) -> list[tuple[float, float]]:
    if len(ring) < 4:
        raise ProviderError("CDL polygon ring must contain at least three distinct vertices")
    points = [wgs84_to_epsg5070(float(coord[0]), float(coord[1])) for coord in ring]
    if points[0] == points[-1]:
        points = points[:-1]
    if len(points) < 3:
        raise ProviderError("CDL polygon ring must contain at least three distinct vertices")
    return points


def _polygon_point_groups(geometry: dict[str, Any]) -> list[dict[str, Any]]:
    """Return signed CropScape rings.

    CropScape GetCDLStat accepts one simple point-polygon at a time. GeoJSON
    interior rings therefore have to be queried separately and subtracted from
    their outer ring. This preserves holes without silently expanding the AOI.
    """
    geometry = validate_geojson_geometry(geometry)
    kind = geometry["type"]
    if kind == "Polygon":
        polygons = [geometry["coordinates"]]
    elif kind == "MultiPolygon":
        polygons = geometry["coordinates"]
    else:
        raise ProviderError("USDA CDL query_geometry requires Polygon or MultiPolygon geometry")

    groups: list[dict[str, Any]] = []
    for polygon_index, polygon in enumerate(polygons):
        if not polygon:
            raise ProviderError("CDL polygon must contain an exterior ring")
        groups.append({
            "polygon_index": polygon_index,
            "ring_index": 0,
            "role": "outer",
            "weight": 1,
            "points": _ring_points(polygon[0]),
        })
        for ring_index, ring in enumerate(polygon[1:], start=1):
            groups.append({
                "polygon_index": polygon_index,
                "ring_index": ring_index,
                "role": "hole",
                "weight": -1,
                "points": _ring_points(ring),
            })
    return groups


def _polygon_area_acres(geometry: dict[str, Any]) -> float:
    """Approximate exact AOI area from EPSG:5070 equal-area polygon rings."""
    square_meters = 0.0
    for group in _polygon_point_groups(geometry):
        points = group["points"]
        area = abs(0.5 * sum(
            points[index][0] * points[(index + 1) % len(points)][1]
            - points[(index + 1) % len(points)][0] * points[index][1]
            for index in range(len(points))
        ))
        square_meters += int(group["weight"]) * area
    if square_meters <= 0:
        raise ProviderError("USDA CDL polygon area must be positive")
    return square_meters / 4046.8564224


class CropScapeClient:
    """Small client for the USDA NASS CropScape GetCDLStat web service."""

    def __init__(
        self,
        opener: Callable[..., Any] | None = None,
        timeout: int = 60,
        *,
        max_attempts: int = 3,
        backoff_seconds: float = 1.0,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        self._opener = opener or urlopen
        self.timeout = timeout
        self.max_attempts = max(1, int(max_attempts))
        self.backoff_seconds = max(0.0, float(backoff_seconds))
        self._sleeper = sleeper or time.sleep

    @staticmethod
    def _error_detail(exc: HTTPError) -> str | None:
        try:
            raw = exc.read()
        except Exception:
            return None
        if not raw:
            return None
        return raw.decode("utf-8", "replace").strip()[:500] or None

    def _fetch_once(self, request: Request) -> tuple[bytes, str, str]:
        try:
            response = self._opener(request, timeout=self.timeout)
            try:
                body = response.read()
                status = getattr(response, "status", 200)
                final_url = response.geturl() if hasattr(response, "geturl") else request.full_url
                content_type = response.headers.get("Content-Type", "") if getattr(response, "headers", None) else ""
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
                f"CropScape returned HTTP {code}{suffix}",
                retryable=code >= 500 or code in {408, 429},
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach CropScape: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(
                f"CropScape returned HTTP {status}",
                retryable=status >= 500 or status in {408, 429},
            )
        return body, final_url, content_type

    def _fetch(self, request: Request) -> tuple[bytes, str, str]:
        last_error: ProviderError | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                return self._fetch_once(request)
            except ProviderError as exc:
                last_error = exc
                if not exc.retryable or attempt >= self.max_attempts:
                    raise
                self._sleeper(self.backoff_seconds * (2 ** (attempt - 1)))
        assert last_error is not None
        raise last_error

    def _stats_from_url(self, url: str) -> tuple[list[dict[str, Any]], dict[str, Any], str, str]:
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/csv, application/json, text/plain, */*"})
        body, final_url, content_type = self._fetch(req)
        text = body.decode("utf-8-sig", "replace").strip()

        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            rows = self._rows(payload)
            return rows, payload, final_url, "json"

        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ProviderError("CropScape statistics URL returned neither JSON nor CSV statistics")
        rows: list[dict[str, Any]] = []
        for source_row in reader:
            if not isinstance(source_row, dict):
                continue
            lookup = {str(key).strip().lower(): value for key, value in source_row.items() if key is not None}
            row: dict[str, Any] = {}
            aliases = {
                "value": ("value", "code", "class"),
                "count": ("count", "counts", "pixelcount", "pixel_count"),
                "category": ("category", "crop", "class_name", "classname"),
                "color": ("color", "colour"),
                "acreage": ("acreage", "acres", "area"),
            }
            for target, names in aliases.items():
                for name in names:
                    if name in lookup and lookup[name] not in (None, ""):
                        row[target] = lookup[name].strip() if isinstance(lookup[name], str) else lookup[name]
                        break
            if "count" not in row and "acreage" not in row:
                raise ProviderSchemaError("CropScape statistics CSV row lacks count and acreage")
            for key in ("value", "count"):
                if key in row:
                    try:
                        row[key] = int(float(row[key]))
                    except (TypeError, ValueError):
                        pass
            if "acreage" in row:
                try:
                    row["acreage"] = float(row["acreage"])
                except (TypeError, ValueError):
                    pass
            rows.append(row)
        if not rows:
            raise ProviderError("CropScape statistics CSV did not contain recognizable statistics rows")
        payload = {
            "format": "csv",
            "fieldnames": [str(name) for name in reader.fieldnames],
            "rows": rows,
            "raw_text": text,
        }
        return rows, payload, final_url, "csv"

    @staticmethod
    def _return_url(body: bytes) -> str | None:
        text = body.decode("utf-8", "replace").strip()
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError:
            return text if text.startswith("https://") else None
        for element in root.iter():
            if element.tag.split("}")[-1] == "returnURL" and element.text:
                value = element.text.strip()
                if value.startswith("https://"):
                    return value
        return None

    @staticmethod
    def _rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
        candidate = payload.get("rows")
        if candidate is None and isinstance(payload.get("data"), dict):
            candidate = payload["data"].get("rows")
        if candidate is None:
            candidate = payload.get("ow")
        if not isinstance(candidate, list):
            raise ProviderError("CropScape statistics JSON is missing a rows/ow array")
        rows: list[dict[str, Any]] = []
        for item in candidate:
            if isinstance(item, (list, tuple)) and len(item) >= 5:
                item = {
                    "value": item[0],
                    "count": item[1],
                    "category": item[2],
                    "color": item[3],
                    "acreage": item[4],
                }
            if not isinstance(item, dict):
                raise ProviderSchemaError("CropScape statistics JSON contains an unrecognised row")
            row = {str(key).lower(): value for key, value in item.items()}
            if "counts" in row and "count" not in row:
                row["count"] = row.pop("counts")
            for key in ("value", "count"):
                if key in row:
                    try:
                        row[key] = int(float(row[key]))
                    except (TypeError, ValueError):
                        pass
            if "acreage" in row:
                try:
                    row["acreage"] = float(row["acreage"])
                except (TypeError, ValueError):
                    pass
            if "count" not in row and "acreage" not in row:
                raise ProviderSchemaError("CropScape statistics row lacks count and acreage")
            rows.append(row)
        return rows

    def statistics(self, year: int, points: list[tuple[float, float]]) -> dict[str, Any]:
        point_text = ",".join(f"{x:.3f},{y:.3f}" for x, y in points)
        # CropScape documents point-polygon GetCDLStat requests with format=csv.
        # The initial service response is an XML wrapper whose returnURL points
        # at the generated statistics file.
        body = urlencode({"year": int(year), "points": point_text, "format": "csv"}).encode("utf-8")
        req = Request(
            CDL_STAT_URL,
            data=body,
            method="POST",
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/xml, text/xml, text/plain, */*",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        response_body, response_url, content_type = self._fetch(req)
        stats_url = self._return_url(response_body)
        if not stats_url:
            raise ProviderError("CropScape GetCDLStat did not return a statistics URL")
        rows, payload, stats_url, response_format = self._stats_from_url(stats_url)
        return {
            "year": int(year),
            "rows": rows,
            "response": payload,
            "response_url": stats_url or response_url,
            "response_format": response_format,
            "initial_content_type": content_type,
        }


class CroplandCROSImageClient:
    """Current USDA CroplandCROS ImageServer polygon-histogram client."""

    def __init__(self, opener: Callable[..., Any] | None = None, timeout: int = 90) -> None:
        self._opener = opener or urlopen
        self.timeout = timeout
        self._classes: dict[int, dict[str, Any]] | None = None

    def _request_json(self, url: str, *, label: str) -> dict[str, Any]:
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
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
                detail = CropScapeClient._error_detail(exc)
            finally:
                close = getattr(exc, "close", None)
                if close:
                    close()
            suffix = f": {detail}" if detail else ""
            raise ProviderError(
                f"USDA CroplandCROS ImageServer returned HTTP {code}{suffix}",
                retryable=code >= 500 or code in {408, 429},
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach USDA CroplandCROS ImageServer: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(
                f"USDA CroplandCROS ImageServer returned HTTP {status}",
                retryable=status >= 500 or status in {408, 429},
            )
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("USDA CroplandCROS ImageServer returned a non-JSON response", retryable=True) from exc
        if not isinstance(payload, dict):
            raise ProviderError("USDA CroplandCROS ImageServer response must be a JSON object", retryable=True)
        if isinstance(payload.get("error"), dict):
            error = payload["error"]
            code = error.get("code")
            message = error.get("message") or "ArcGIS service error"
            raise ProviderError(
                f"USDA CroplandCROS ImageServer returned error {code}: {message}",
                retryable=isinstance(code, int) and (code >= 500 or code in {408, 429}),
            )
        return payload

    def _class_lookup(self) -> dict[int, dict[str, Any]]:
        if self._classes is not None:
            return self._classes
        payload = self._request_json(f"{CDL_IMAGE_RAT_URL}?f=json", label="USDA CroplandCROS raster attribute table")
        classes: dict[int, dict[str, Any]] = {}
        features = payload.get("features")
        if not isinstance(features, list):
            raise ProviderSchemaError("USDA CroplandCROS raster attribute table lacks a features array")
        for feature in features:
            attrs = feature.get("attributes") if isinstance(feature, dict) else None
            if not isinstance(attrs, dict):
                continue
            try:
                value = int(attrs.get("Value"))
            except (TypeError, ValueError):
                continue
            color = None
            try:
                color = f"#{int(attrs.get('Red',0)):02X}{int(attrs.get('Green',0)):02X}{int(attrs.get('Blue',0)):02X}"
            except (TypeError, ValueError):
                pass
            classes[value] = {"category": attrs.get("Class_Names"), "color": color}
        if not classes:
            raise ProviderSchemaError("USDA CroplandCROS raster attribute table has no readable classes")
        self._classes = classes
        return classes

    @staticmethod
    def _mosaic_rule(year: int) -> dict[str, Any]:
        return {
            "mosaicMethod": "esriMosaicAttribute",
            "sortField": "Year",
            "sortValue": int(year),
            "ascending": False,
            "where": f"Year = {int(year)}",
            "mosaicOperation": "MT_FIRST",
        }

    def _sample_statistics(
        self,
        year: int,
        geometry: dict[str, Any],
        *,
        pixel_size: int,
        mosaic_rule: dict[str, Any],
        fallback_from: str | None = None,
    ) -> dict[str, Any]:
        area_acres = _polygon_area_acres(geometry)
        area_square_meters = area_acres * 4046.8564224
        native_pixel_count = max(1, int(round(area_square_meters / float(pixel_size * pixel_size))))
        sample_count = min(900, max(100, native_pixel_count))
        params = {
            "geometry": json.dumps(geojson_to_esri_polygon(geometry), separators=(",", ":")),
            "geometryType": "esriGeometryPolygon",
            "mosaicRule": json.dumps(mosaic_rule, separators=(",", ":")),
            "pixelSize": f"{pixel_size},{pixel_size}",
            "sampleCount": sample_count,
            "returnFirstValueOnly": "true",
            "interpolation": "RSP_NearestNeighbor",
            "outFields": "Year,Category,Name",
            "f": "json",
        }
        request_url = f"{CDL_IMAGE_SAMPLES_URL}?{urlencode(params)}"
        payload = self._request_json(request_url, label="USDA CroplandCROS polygon samples")
        samples = payload.get("samples")
        if not isinstance(samples, list) or not samples:
            raise ProviderError("USDA CroplandCROS polygon samples response contains no samples", retryable=True)

        counts: dict[int, int] = {}
        for sample in samples:
            if not isinstance(sample, dict):
                continue
            value = sample.get("value")
            if isinstance(value, str):
                value = value.split(",", 1)[0].strip()
            try:
                class_value = int(float(value))
            except (TypeError, ValueError):
                continue
            if class_value <= 0:
                continue
            counts[class_value] = counts.get(class_value, 0) + 1
        valid_count = sum(counts.values())
        if valid_count <= 0:
            raise ProviderError("USDA CroplandCROS polygon samples contain no classified CDL values", retryable=True)

        classes = self._class_lookup()
        rows: list[dict[str, Any]] = []
        for value, count in sorted(counts.items()):
            class_info = classes.get(value, {})
            share = count / valid_count
            rows.append({
                "value": value,
                "count": count,
                "category": class_info.get("category"),
                "color": class_info.get("color"),
                "acreage": area_acres * share,
                "sample_share": share,
            })
        result = {
            "year": int(year),
            "rows": rows,
            "response": payload,
            "response_url": request_url,
            "response_format": "arcgis-image-samples",
            "pixel_size_m": pixel_size,
            "sample_count_requested": sample_count,
            "sample_count_returned": len(samples),
            "classified_sample_count": valid_count,
            "aoi_area_acres": area_acres,
            "analysis_method": "croplandcros-image-service-polygon-samples",
        }
        if fallback_from:
            result["fallback_from"] = fallback_from
        return result

    def statistics(self, year: int, geometry: dict[str, Any]) -> dict[str, Any]:
        pixel_size = 10 if int(year) >= 2024 else 30
        esri_geometry = geojson_to_esri_polygon(geometry)
        mosaic_rule = self._mosaic_rule(year)
        params = {
            "geometry": json.dumps(esri_geometry, separators=(",", ":")),
            "geometryType": "esriGeometryPolygon",
            "mosaicRule": json.dumps(mosaic_rule, separators=(",", ":")),
            "pixelSize": f"{pixel_size},{pixel_size}",
            "f": "json",
        }
        request_url = f"{CDL_IMAGE_STATS_URL}?{urlencode(params)}"
        try:
            payload = self._request_json(request_url, label="USDA CroplandCROS polygon histogram")
        except ProviderError as exc:
            if not exc.retryable:
                raise
            return self._sample_statistics(
                year, geometry, pixel_size=pixel_size, mosaic_rule=mosaic_rule, fallback_from=str(exc)
            )

        histograms = payload.get("histograms")
        if not isinstance(histograms, list) or not histograms or not isinstance(histograms[0], dict):
            return self._sample_statistics(
                year,
                geometry,
                pixel_size=pixel_size,
                mosaic_rule=mosaic_rule,
                fallback_from=(
                    "computeStatisticsHistograms returned no histogram; "
                    f"response keys: {', '.join(sorted(str(key) for key in payload)) or 'none'}"
                ),
            )
        histogram = histograms[0]
        counts = histogram.get("counts")
        if not isinstance(counts, list):
            raise ProviderError("USDA CroplandCROS polygon histogram is missing counts", retryable=True)
        try:
            minimum = float(histogram.get("min"))
            maximum = float(histogram.get("max"))
            size = int(histogram.get("size"))
        except (TypeError, ValueError) as exc:
            raise ProviderError("USDA CroplandCROS polygon histogram metadata is invalid", retryable=True) from exc
        if size <= 0 or len(counts) != size:
            raise ProviderError("USDA CroplandCROS polygon histogram size does not match counts", retryable=True)
        width = (maximum - minimum) / size
        classes = self._class_lookup()
        rows: list[dict[str, Any]] = []
        square_meters_per_pixel = float(pixel_size * pixel_size)
        for index, count_value in enumerate(counts):
            try:
                count = int(count_value)
            except (TypeError, ValueError) as exc:
                raise ProviderSchemaError("USDA CroplandCROS histogram count is not numeric") from exc
            if count <= 0:
                continue
            value = int(round(minimum + (index + 0.5) * width))
            class_info = classes.get(value, {})
            rows.append({
                "value": value,
                "count": count,
                "category": class_info.get("category"),
                "color": class_info.get("color"),
                "acreage": count * square_meters_per_pixel / 4046.8564224,
            })
        return {
            "year": int(year),
            "rows": rows,
            "response": payload,
            "response_url": request_url,
            "response_format": "arcgis-image-histogram",
            "pixel_size_m": pixel_size,
            "analysis_method": "croplandcros-image-service-polygon-histogram",
        }



class USDACDLProvider(AcquisitionProvider):
    """Acquire annual parcel-scale CropScape CDL pixel-count statistics."""

    name = "usda-cdl"
    version = "4"
    supported_operations = ("query_geometry", "query_bbox")

    def __init__(self, client: CropScapeClient | None = None, image_client: CroplandCROSImageClient | None = None) -> None:
        self.client = client or CropScapeClient()
        self.image_client = image_client or CroplandCROSImageClient()
        self._prefer_image_service = client is None

    @staticmethod
    def _archive(request: AcquisitionRequest, payload: dict[str, Any]) -> Path:
        raw = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
        digest = hashlib.sha256(raw).hexdigest()
        target = request.archive_root / request.provider / request.job_id / f"cdl-history-{digest[:12]}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != raw:
            raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        if not target.exists():
            target.write_bytes(raw)
        return target

    @staticmethod
    def _geometry(request: AcquisitionRequest) -> tuple[dict[str, Any], str | None]:
        if request.aoi and isinstance(request.aoi.get("geometry"), dict):
            return validate_geojson_geometry(request.aoi["geometry"]), str(request.aoi.get("id") or "") or None
        if request.operation == "query_bbox":
            bbox = request.parameters.get("bbox")
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise ProviderError("query_bbox requires bbox: [xmin, ymin, xmax, ymax]")
            return bbox_geojson(tuple(float(v) for v in bbox)), None
        geometry = request.parameters.get("geometry")
        if isinstance(geometry, dict):
            return validate_geojson_geometry(geometry), None
        raise ProviderError("USDA CDL query requires a referenced AOI, geometry, or bbox")

    @staticmethod
    def _years(parameters: dict[str, Any]) -> list[int]:
        years = parameters.get("years")
        if years is None:
            start = int(parameters.get("start_year", MIN_NATIONAL_YEAR))
            end = int(parameters.get("end_year", MAX_IMPLEMENTED_YEAR))
            years = list(range(start, end + 1))
        if not isinstance(years, (list, tuple)) or not years:
            raise ProviderError("USDA CDL years must be a non-empty list")
        normalized = sorted({int(year) for year in years})
        if normalized[0] < MIN_NATIONAL_YEAR or normalized[-1] > MAX_IMPLEMENTED_YEAR:
            raise ProviderError(
                f"USDA CDL national history provider currently supports {MIN_NATIONAL_YEAR}-{MAX_IMPLEMENTED_YEAR}"
            )
        return normalized

    @staticmethod
    def _top_rows(rows: list[dict[str, Any]], limit: int = 5) -> list[dict[str, Any]]:
        def acreage(row: dict[str, Any]) -> float:
            value = row.get("acreage")
            try:
                return float(value)
            except (TypeError, ValueError):
                return -1.0
        return [
            {k: row.get(k) for k in ("value", "category", "count", "acreage", "color") if row.get(k) is not None}
            for row in sorted(rows, key=acreage, reverse=True)[:limit]
        ]

    def query_geometry(self, request: AcquisitionRequest) -> AcquisitionResult:
        return self._query(request)

    def query_bbox(self, request: AcquisitionRequest) -> AcquisitionResult:
        return self._query(request)

    def _query(self, request: AcquisitionRequest) -> AcquisitionResult:
        geometry, aoi_id = self._geometry(request)
        groups = _polygon_point_groups(geometry)
        years = self._years(request.parameters)
        metadata: dict[str, Any] = {
            "authority": "USDA National Agricultural Statistics Service (NASS)",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "service_url": CDL_STAT_URL,
            "fallback_service_url": CDL_IMAGE_STATS_URL,
            "source_home": CDL_HOME,
            "aoi_id": aoi_id,
            "years": years,
            "polygon_part_count": sum(1 for group in groups if group["role"] == "outer"),
            "polygon_ring_count": len(groups),
            "interior_hole_count": sum(1 for group in groups if group["role"] == "hole"),
            "projected_vertex_count": sum(len(group["points"]) for group in groups),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": (
                "CropScape GetCDLStat reports raw CDL pixel-count acreage by land-cover category. "
                "These are not official NASS acreage estimates and do not expose farmer-reported records."
            ),
        }
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would query USDA CDL statistics for {len(years)} year(s) across {len(groups)} signed polygon ring(s)",
                metadata=metadata,
            )

        yearly: list[dict[str, Any]] = []
        for year in years:
            if self._prefer_image_service:
                image_result = self.image_client.statistics(year, geometry)
                rows = image_result["rows"]
                yearly.append({
                    "year": year,
                    "rows": rows,
                    "top_categories_by_reported_acreage": self._top_rows(rows),
                    "parts": [image_result],
                    "analysis_method": image_result["analysis_method"],
                })
                continue

            part_results: list[dict[str, Any]] = []
            merged: dict[tuple[Any, Any], dict[str, Any]] = {}
            try:
                for group in groups:
                    part = self.client.statistics(year, group["points"])
                    part = {
                        **part,
                        "polygon_index": group["polygon_index"],
                        "ring_index": group["ring_index"],
                        "ring_role": group["role"],
                        "weight": group["weight"],
                    }
                    part_results.append(part)
                    weight = int(group["weight"])
                    for row in part["rows"]:
                        key = (row.get("value"), row.get("category"))
                        if key not in merged:
                            merged[key] = {
                                key_name: value
                                for key_name, value in row.items()
                                if key_name not in {"count", "acreage"}
                            }
                        current = merged[key]
                        for numeric_key in ("count", "acreage"):
                            if numeric_key not in row:
                                continue
                            try:
                                delta = float(row.get(numeric_key) or 0) * weight
                                current[numeric_key] = float(current.get(numeric_key) or 0) + delta
                            except (TypeError, ValueError):
                                pass
            except ProviderError as exc:
                if not exc.retryable:
                    raise
                self._prefer_image_service = True
                image_result = self.image_client.statistics(year, geometry)
                rows = image_result["rows"]
                yearly.append({
                    "year": year,
                    "rows": rows,
                    "top_categories_by_reported_acreage": self._top_rows(rows),
                    "parts": [image_result],
                    "analysis_method": image_result["analysis_method"],
                    "fallback_from": str(exc),
                })
                continue

            rows: list[dict[str, Any]] = []
            for key, row in merged.items():
                count = row.get("count")
                acreage = row.get("acreage")
                try:
                    numeric_count = float(count or 0)
                except (TypeError, ValueError):
                    numeric_count = 0.0
                try:
                    numeric_acreage = float(acreage or 0)
                except (TypeError, ValueError):
                    numeric_acreage = 0.0
                if numeric_count < -1e-9 or numeric_acreage < -1e-6:
                    raise ProviderError(
                        f"CropScape hole subtraction produced a negative statistic for class {key}; "
                        "use a raster intersection workflow for this AOI"
                    )
                if "count" in row:
                    row["count"] = max(0, int(round(numeric_count)))
                if "acreage" in row:
                    row["acreage"] = max(0.0, numeric_acreage)
                if row.get("count", 0) == 0 and float(row.get("acreage") or 0) <= 1e-9:
                    continue
                rows.append(row)
            yearly.append({
                "year": year,
                "rows": rows,
                "top_categories_by_reported_acreage": self._top_rows(rows),
                "parts": part_results,
                "analysis_method": "cropscape-getcdlstat-ring-composition",
            })

        payload = {
            "query": {
                "aoi_id": aoi_id,
                "years": years,
                "coordinate_projection": "EPSG:5070 NAD83 / Conus Albers",
                "polygon_part_count": metadata["polygon_part_count"],
                "polygon_ring_count": metadata["polygon_ring_count"],
                "interior_hole_count": metadata["interior_hole_count"],
            },
            "yearly_statistics": yearly,
            "source": {
                "authority": metadata["authority"],
                "primary_service": CDL_STAT_URL,
                "fallback_service": CDL_IMAGE_STATS_URL,
            },
            "limitations": [
                "GetCDLStat acreage is derived from classified raster pixel counts and is not an official NASS acreage estimate.",
                "CDL is remote-sensing land-cover evidence; it does not reveal farmer-reported field records or legal/operator arrangements.",
                "For GeoJSON polygons with interior holes, the CropScape path composes signed ring statistics; the current CroplandCROS ImageServer fallback submits the exact polygon geometry directly.",
                "ImageServer fallback acreage values are approximate. Histogram results convert pixel counts at the requested 30 m (2008-2023) or 10 m (2024-2025) resolution; when the service does not return a histogram, bounded polygon samples are converted to acreage shares using the equal-area AOI size.",
            ],
        }
        artifact = self._archive(request, payload)
        metadata["year_count"] = len(yearly)
        metadata["years_with_rows"] = [item["year"] for item in yearly if item["rows"]]
        return AcquisitionResult(
            "completed",
            f"Archived USDA CDL statistics for {len(yearly)} year(s)",
            [artifact],
            metadata,
        )
