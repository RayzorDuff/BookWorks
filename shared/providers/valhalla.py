#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import yaml

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError

DEFAULT_ENDPOINT = "https://valhalla1.openstreetmap.de/isochrone"
OSRM_TABLE_ENDPOINT = "https://router.project-osrm.org/table/v1/driving"
USER_AGENT = "BookWorks/3.3"
CLIENT_ID = "bookworks-property-research"
LOCAL_CONFIG = Path(os.environ.get("BOOKWORKS_CONFIG") or Path(os.environ.get("BOOKWORKS_COLLECTION_ROOT") or ".") / ".bookworks.local.yml")


def load_local_api_keys(config_path: Path | None = None) -> dict[str, str]:
    """Load optional machine-local routing API keys from .bookworks.local.yml.

    Keys are intentionally confined to the ignored local configuration file and
    are never copied into acquisition job records or archived source payloads.
    """
    path = config_path or LOCAL_CONFIG
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ProviderError(f"Unable to load local BookWorks configuration {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProviderError(f"{path} must contain a YAML mapping")
    raw = data.get("api_keys") or {}
    if not isinstance(raw, dict):
        raise ProviderError(f"{path}: api_keys must be a mapping")
    allowed = {"OPENROUTESERVICE_API_KEY", "HERE_API_KEY"}
    result: dict[str, str] = {}
    for key, value in raw.items():
        if key not in allowed:
            continue
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            raise ProviderError(f"{path}: api_keys.{key} must be a string")
        result[key] = value.strip()
    return result


class ValhallaClient:
    """Dependency-free client for Valhalla's GeoJSON isochrone service."""

    def __init__(self, opener: Callable[..., Any] | None = None, timeout: int = 45, attempts: int = 1, retry_delay: float = 2.0) -> None:
        self._opener = opener or urlopen
        self.timeout = timeout
        self.attempts = max(1, int(attempts))
        self.retry_delay = max(0.0, float(retry_delay))

    def isochrone(self, endpoint: str, payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        req = Request(
            endpoint,
            data=body,
            headers={
                "User-Agent": USER_AGENT,
                "X-Client-Id": CLIENT_ID,
                "Accept": "application/json, application/geo+json",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        raw = b""
        status = 0
        final_url = endpoint
        last_error: Exception | None = None
        for attempt in range(1, self.attempts + 1):
            try:
                response = self._opener(req, timeout=self.timeout)
                try:
                    raw = response.read()
                    status = getattr(response, "status", 200)
                    final_url = response.geturl() if hasattr(response, "geturl") else endpoint
                finally:
                    close = getattr(response, "close", None)
                    if close:
                        close()
                last_error = None
                break
            except HTTPError as exc:
                retryable = exc.code >= 500 or exc.code in {408, 429}
                last_error = exc
                if not retryable or attempt >= self.attempts:
                    raise ProviderError(
                        f"Valhalla returned HTTP {exc.code} after {attempt} attempt(s)",
                        retryable=retryable,
                    ) from exc
            except (URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt >= self.attempts:
                    raise ProviderError(
                        f"Could not reach Valhalla after {attempt} attempt(s): {exc}",
                        retryable=True,
                    ) from exc
            if self.retry_delay:
                time.sleep(self.retry_delay * attempt)
        if last_error is not None:
            raise ProviderError(f"Could not reach Valhalla: {last_error}", retryable=True)
        if status >= 400:
            raise ProviderError(f"Valhalla returned HTTP {status}", retryable=status >= 500)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("Valhalla returned a non-JSON response") from exc
        if not isinstance(data, dict):
            raise ProviderError("Valhalla response must be a JSON object")
        if data.get("error") or data.get("error_code"):
            raise ProviderError(f"Valhalla error: {data.get('error') or data.get('error_code')}")
        if data.get("type") != "FeatureCollection" or not isinstance(data.get("features"), list):
            raise ProviderSchemaError("Valhalla isochrone response is not a GeoJSON FeatureCollection")
        if not data["features"] or not all(
            isinstance(item, dict) and isinstance(item.get("geometry"), dict) for item in data["features"]
        ):
            raise ProviderSchemaError("Valhalla isochrone response has no contour geometry")
        return data, final_url


HERE_ISOLINE_ENDPOINT = "https://isoline.router.hereapi.com/v8/isolines"
ORS_ISOCHRONE_ENDPOINT = "https://api.openrouteservice.org/v2/isochrones/driving-car"
_FLEX_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_FLEX_DECODE = {char: index for index, char in enumerate(_FLEX_ALPHABET)}


def decode_flexible_polyline(encoded: str) -> list[tuple[float, float]]:
    """Decode HERE Flexible Polyline v1 into ``(lat, lon)`` pairs.

    This is a small dependency-free implementation of HERE's MIT-licensed
    Flexible Polyline v1 format. Third-dimension values, when present, are
    consumed but intentionally omitted because BookWorks needs only 2D isoline
    geometry.
    """

    if not encoded:
        raise ProviderError("HERE isoline returned an empty flexible polyline")
    index = 0

    def unsigned_varint() -> int:
        nonlocal index
        result = 0
        shift = 0
        while True:
            if index >= len(encoded):
                raise ProviderError("HERE flexible polyline ended unexpectedly")
            try:
                value = _FLEX_DECODE[encoded[index]]
            except KeyError as exc:
                raise ProviderError("HERE flexible polyline contains an invalid character") from exc
            index += 1
            result |= (value & 0x1F) << shift
            if value < 0x20:
                return result
            shift += 5
            if shift > 60:
                raise ProviderError("HERE flexible polyline varint is too large")

    def signed_varint() -> int:
        value = unsigned_varint()
        return -(value >> 1) - 1 if value & 1 else value >> 1

    version = unsigned_varint()
    if version != 1:
        raise ProviderError(f"Unsupported HERE flexible polyline version: {version}")
    header = unsigned_varint()
    precision = header & 15
    third_dimension = (header >> 4) & 7
    third_precision = (header >> 7) & 15
    factor = 10 ** precision
    third_factor = 10 ** third_precision
    last_lat = 0
    last_lon = 0
    last_third = 0
    output: list[tuple[float, float]] = []
    while index < len(encoded):
        last_lat += signed_varint()
        last_lon += signed_varint()
        if third_dimension:
            last_third += signed_varint()
            _ = last_third / third_factor
        output.append((last_lat / factor, last_lon / factor))
    if len(output) < 3:
        raise ProviderError("HERE isoline polygon contains fewer than three points")
    return output


class HereIsolineClient:
    """High-quality true-isoline client for HERE Isoline Routing API v8."""

    def __init__(
        self,
        opener: Callable[..., Any] | None = None,
        *,
        endpoint: str = HERE_ISOLINE_ENDPOINT,
        timeout: int = 60,
    ) -> None:
        self._opener = opener or urlopen
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout

    def isochrone(self, api_key: str, lat: float, lon: float, contours: list[int]) -> tuple[dict[str, Any], str, dict[str, Any]]:
        params = {
            "transportMode": "car",
            "origin": f"{lat:.7f},{lon:.7f}",
            "range[type]": "time",
            "range[values]": ",".join(str(minute * 60) for minute in contours),
            "routingMode": "fast",
            # Planning mode intentionally avoids live/time-of-day traffic so the
            # property-search contour remains reasonably reproducible.
            "departureTime": "any",
            "optimizeFor": "quality",
            "apiKey": api_key,
        }
        url = f"{self.endpoint}?{urlencode(params)}"
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}, method="GET")
        try:
            response = self._opener(req, timeout=self.timeout)
            try:
                raw = response.read()
                status = getattr(response, "status", 200)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            raise ProviderError(f"HERE Isoline returned HTTP {exc.code}", retryable=exc.code >= 500 or exc.code in {408, 429}) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach HERE Isoline: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(f"HERE Isoline returned HTTP {status}", retryable=status >= 500)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("HERE Isoline returned a non-JSON response") from exc
        isolines = data.get("isolines") if isinstance(data, dict) else None
        if not isinstance(isolines, list) or not isolines:
            raise ProviderError("HERE Isoline response is missing isolines")

        features: list[dict[str, Any]] = []
        for isoline in isolines:
            if not isinstance(isoline, dict):
                continue
            range_data = isoline.get("range") or {}
            try:
                minute = int(round(float(range_data.get("value")) / 60.0))
            except (TypeError, ValueError):
                continue
            polygons = isoline.get("polygons") or []
            components: list[list[list[list[float]]]] = []
            for polygon in polygons:
                if not isinstance(polygon, dict) or not polygon.get("outer"):
                    continue
                points = decode_flexible_polyline(str(polygon["outer"]))
                ring = [[lon_value, lat_value] for lat_value, lon_value in points]
                if ring and ring[0] != ring[-1]:
                    ring.append(list(ring[0]))
                components.append([ring])
            if not components:
                continue
            if len(components) == 1:
                geometry: dict[str, Any] = {"type": "Polygon", "coordinates": components[0]}
            else:
                geometry = {"type": "MultiPolygon", "coordinates": components}
            features.append({
                "type": "Feature",
                "properties": {
                    "contour": minute,
                    "time": minute,
                    "source": "here-isoline-v8",
                    "planning_mode": True,
                    "optimize_for": "quality",
                },
                "geometry": geometry,
            })
        if not features:
            raise ProviderError("HERE Isoline response contained no usable polygon geometry")
        response_geojson = {"type": "FeatureCollection", "features": features}
        metadata = {
            "provider": "HERE",
            "endpoint": self.endpoint,
            "method": "native-quality-isoline-planning-mode",
            "optimization": "quality",
            "departure_time": "any",
            "traffic_note": "Planning mode excludes live/time-of-day traffic; long-term closures may still affect results.",
        }
        return response_geojson, self.endpoint, metadata


class OpenRouteServiceIsochroneClient:
    """Managed true-isochrone fallback using openrouteservice's public API."""

    def __init__(
        self,
        opener: Callable[..., Any] | None = None,
        *,
        endpoint: str = ORS_ISOCHRONE_ENDPOINT,
        timeout: int = 60,
    ) -> None:
        self._opener = opener or urlopen
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout

    def isochrone(self, api_key: str, lat: float, lon: float, contours: list[int]) -> tuple[dict[str, Any], str, dict[str, Any]]:
        body_data = {
            "locations": [[lon, lat]],
            "range": [minute * 60 for minute in contours],
            "range_type": "time",
            "location_type": "start",
            "smoothing": 0.0,
        }
        body = json.dumps(body_data, separators=(",", ":")).encode("utf-8")
        req = Request(
            self.endpoint,
            data=body,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, application/geo+json",
                "Content-Type": "application/json",
                "Authorization": api_key,
            },
            method="POST",
        )
        try:
            response = self._opener(req, timeout=self.timeout)
            try:
                raw = response.read()
                status = getattr(response, "status", 200)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            raise ProviderError(f"openrouteservice Isochrones returned HTTP {exc.code}", retryable=exc.code >= 500 or exc.code in {408, 429}) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach openrouteservice Isochrones: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(f"openrouteservice Isochrones returned HTTP {status}", retryable=status >= 500)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("openrouteservice Isochrones returned a non-JSON response") from exc
        if not isinstance(data, dict) or data.get("type") != "FeatureCollection" or not isinstance(data.get("features"), list):
            raise ProviderError("openrouteservice Isochrones response is not a GeoJSON FeatureCollection")

        normalized: list[dict[str, Any]] = []
        for index, feature in enumerate(data["features"]):
            if not isinstance(feature, dict) or not isinstance(feature.get("geometry"), dict):
                continue
            props = dict(feature.get("properties") or {})
            value = props.get("value")
            try:
                numeric = float(value)
                minute = int(round(numeric / 60.0)) if numeric > max(contours) * 2 else int(round(numeric))
            except (TypeError, ValueError):
                minute = contours[min(index, len(contours) - 1)]
            props.update({"contour": minute, "time": minute, "source": "openrouteservice-isochrones"})
            normalized.append({"type": "Feature", "properties": props, "geometry": feature["geometry"]})
        if not normalized:
            raise ProviderError("openrouteservice Isochrones response contained no usable polygon geometry")
        response_geojson = {"type": "FeatureCollection", "features": normalized}
        metadata = {
            "provider": "openrouteservice",
            "endpoint": self.endpoint,
            "method": "native-isochrone",
            "profile": "driving-car",
            "smoothing": 0.0,
        }
        return response_geojson, self.endpoint, metadata


def _destination(lat: float, lon: float, bearing_deg: float, distance_miles: float) -> tuple[float, float]:
    """Return a WGS84 destination using a spherical-earth approximation."""
    radius_miles = 3958.7613
    angular = distance_miles / radius_miles
    bearing = math.radians(bearing_deg)
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    lat2 = math.asin(math.sin(lat1) * math.cos(angular) + math.cos(lat1) * math.sin(angular) * math.cos(bearing))
    lon2 = lon1 + math.atan2(
        math.sin(bearing) * math.sin(angular) * math.cos(lat1),
        math.cos(angular) - math.sin(lat1) * math.sin(lat2),
    )
    return math.degrees(lat2), math.degrees(lon2)


class OSRMRadialIsochroneClient:
    """Small no-key road-time fallback using OSRM's public table service.

    OSRM does not expose an isochrone endpoint on its public demo server. This
    fallback samples radial destinations, obtains road-network travel times from
    OSRM's table service, and interpolates a conservative screening polygon for
    each requested time. It is intentionally marked as an approximation in all
    archived metadata and should not be presented as an exact Valhalla contour.
    """

    def __init__(
        self,
        opener: Callable[..., Any] | None = None,
        *,
        endpoint: str = OSRM_TABLE_ENDPOINT,
        timeout: int = 45,
        bearings: int = 48,
        radii_miles: tuple[float, ...] | None = None,
        batch_size: int = 60,
        request_delay: float = 1.05,
    ) -> None:
        self._opener = opener or urlopen
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self.bearings = max(4, int(bearings))
        self.radii_miles = radii_miles or tuple(float(x) for x in range(3, 31, 3))
        self.batch_size = max(10, min(int(batch_size), 90))
        self.request_delay = max(0.0, float(request_delay))

    def _table(self, origin: tuple[float, float], destinations: list[tuple[float, float]]) -> list[float | None]:
        # OSRM coordinate order is longitude,latitude.
        coords = [origin, *destinations]
        coord_text = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in coords)
        params = urlencode({
            "sources": "0",
            "destinations": ";".join(str(i) for i in range(1, len(coords))),
            "annotations": "duration",
        })
        url = f"{self.endpoint}/{coord_text}?{params}"
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}, method="GET")
        try:
            response = self._opener(req, timeout=self.timeout)
            try:
                raw = response.read()
                status = getattr(response, "status", 200)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            raise ProviderError(f"OSRM fallback returned HTTP {exc.code}", retryable=exc.code >= 500 or exc.code in {408, 429}) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach OSRM fallback: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(f"OSRM fallback returned HTTP {status}", retryable=status >= 500)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("OSRM fallback returned a non-JSON response") from exc
        if not isinstance(data, dict) or data.get("code") != "Ok":
            raise ProviderError(f"OSRM fallback error: {data.get('message') if isinstance(data, dict) else 'invalid response'}")
        durations = data.get("durations")
        if not isinstance(durations, list) or not durations or not isinstance(durations[0], list):
            raise ProviderError("OSRM fallback table response is missing durations")
        row = durations[0]
        if len(row) != len(destinations):
            raise ProviderError("OSRM fallback returned an unexpected duration count")
        return [float(value) if value is not None else None for value in row]

    @staticmethod
    def _radius_for_threshold(samples: list[tuple[float, float | None]], threshold_seconds: float) -> float:
        reachable = [(radius, duration) for radius, duration in samples if duration is not None and duration <= threshold_seconds]
        if not reachable:
            first = next(((radius, duration) for radius, duration in samples if duration is not None and duration > 0), None)
            if first is None:
                return 0.25
            radius, duration = first
            return max(0.25, radius * threshold_seconds / duration)
        lower_radius, lower_duration = max(reachable, key=lambda item: item[0])
        upper = next(
            ((radius, duration) for radius, duration in samples if radius > lower_radius and duration is not None and duration > threshold_seconds),
            None,
        )
        if upper is None:
            return lower_radius
        upper_radius, upper_duration = upper
        if upper_duration <= lower_duration:
            return lower_radius
        fraction = (threshold_seconds - lower_duration) / (upper_duration - lower_duration)
        return lower_radius + max(0.0, min(1.0, fraction)) * (upper_radius - lower_radius)

    def isochrone(self, lat: float, lon: float, contours: list[int]) -> tuple[dict[str, Any], str, dict[str, Any]]:
        bearings = [i * 360.0 / self.bearings for i in range(self.bearings)]
        tagged_destinations: list[tuple[int, float, tuple[float, float]]] = []
        for index, bearing in enumerate(bearings):
            for radius in self.radii_miles:
                tagged_destinations.append((index, radius, _destination(lat, lon, bearing, radius)))

        durations_by_bearing: dict[int, list[tuple[float, float | None]]] = {i: [] for i in range(self.bearings)}
        for offset in range(0, len(tagged_destinations), self.batch_size):
            batch = tagged_destinations[offset:offset + self.batch_size]
            durations = self._table((lat, lon), [item[2] for item in batch])
            for (bearing_index, radius, _), duration in zip(batch, durations):
                durations_by_bearing[bearing_index].append((radius, duration))
            if self.request_delay and offset + self.batch_size < len(tagged_destinations):
                time.sleep(self.request_delay)

        if all(duration is None for rows in durations_by_bearing.values() for _, duration in rows):
            raise ProviderError("OSRM fallback returned no routable destination")

        features: list[dict[str, Any]] = []
        for minute in sorted(contours):
            threshold = minute * 60.0
            ring: list[list[float]] = []
            for index, bearing in enumerate(bearings):
                samples = sorted(durations_by_bearing[index])
                radius = self._radius_for_threshold(samples, threshold)
                point_lat, point_lon = _destination(lat, lon, bearing, radius)
                ring.append([point_lon, point_lat])
            if ring:
                ring.append(list(ring[0]))
            features.append({
                "type": "Feature",
                "properties": {
                    "contour": minute,
                    "time": minute,
                    "source": "osrm-radial-fallback",
                    "approximation": "radial-sampled-road-network",
                },
                "geometry": {"type": "Polygon", "coordinates": [ring]},
            })
        response = {"type": "FeatureCollection", "features": features}
        metadata = {
            "provider": "OSRM",
            "endpoint": self.endpoint,
            "method": "radial-sampled-road-network",
            "bearings": self.bearings,
            "radii_miles": list(self.radii_miles),
            "table_requests": math.ceil(len(tagged_destinations) / self.batch_size),
            "limitation": "Approximate screening polygons derived from sampled OSRM road-network durations; not exact isochrones.",
        }
        return response, self.endpoint, metadata


class ValhallaProvider(AcquisitionProvider):
    """Acquire drive-time contours through a quality-ranked routing chain.

    Credentialed true-isoline services are preferred when their environment
    variables are present. The public Valhalla service remains the no-key native
    isochrone fallback, and OSRM radial sampling is the final approximate fallback.
    """

    name = "valhalla"
    version = "3"
    supported_operations = ("isochrone",)

    def __init__(
        self,
        client: ValhallaClient | None = None,
        fallback_client: OSRMRadialIsochroneClient | None = None,
        here_client: HereIsolineClient | None = None,
        ors_client: OpenRouteServiceIsochroneClient | None = None,
        environ: dict[str, str] | None = None,
        local_api_keys: dict[str, str] | None = None,
        local_config_path: Path | None = None,
    ) -> None:
        self.client = client or ValhallaClient()
        self.fallback_client = fallback_client or OSRMRadialIsochroneClient()
        self.here_client = here_client or HereIsolineClient()
        self.ors_client = ors_client or OpenRouteServiceIsochroneClient()
        self.environ = os.environ if environ is None else environ
        self.local_api_keys = load_local_api_keys(local_config_path) if local_api_keys is None else local_api_keys

    def _credential(self, name: str) -> str | None:
        # A shell/environment override wins over the machine-local config file.
        value = self.environ.get(name) or self.local_api_keys.get(name)
        return value.strip() if isinstance(value, str) and value.strip() else None

    @staticmethod
    def _archive(request: AcquisitionRequest, payload: dict[str, Any]) -> Path:
        body = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
        digest = hashlib.sha256(body).hexdigest()
        target = request.archive_root / request.provider / request.job_id / f"isochrone-{digest[:12]}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != body:
            raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        if not target.exists():
            target.write_bytes(body)
        return target

    @staticmethod
    def _parameters(parameters: dict[str, Any]) -> tuple[float, float, list[int], str, str, bool]:
        try:
            lat = float(parameters["lat"])
            lon = float(parameters["lon"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError("Road-network isochrone requires numeric lat and lon") from exc
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ProviderError("Isochrone lat/lon are outside valid WGS84 bounds")
        raw_contours = parameters.get("contours_minutes") or [10, 15, 20]
        if not isinstance(raw_contours, list) or not raw_contours:
            raise ProviderError("contours_minutes must be a non-empty list")
        try:
            contours = sorted({int(value) for value in raw_contours})
        except (TypeError, ValueError) as exc:
            raise ProviderError("contours_minutes must contain integers") from exc
        if any(value <= 0 for value in contours) or len(contours) > 4:
            raise ProviderError("Road-network isochrone supports one to four positive contour intervals")
        costing = str(parameters.get("costing") or "auto")
        endpoint = str(parameters.get("endpoint") or DEFAULT_ENDPOINT)
        if not endpoint.startswith("https://"):
            raise ProviderError("Valhalla endpoint must use https")
        polygons = bool(parameters.get("polygons", True))
        return lat, lon, contours, costing, endpoint, polygons

    def _configured_chain(self, request: AcquisitionRequest) -> list[str]:
        chain: list[str] = []
        if self._credential("HERE_API_KEY") and not request.parameters.get("disable_here_isoline"):
            chain.append("HERE")
        if self._credential("OPENROUTESERVICE_API_KEY") and not request.parameters.get("disable_openrouteservice"):
            chain.append("openrouteservice")
        if not request.parameters.get("disable_valhalla_native"):
            chain.append("Valhalla")
        if not request.parameters.get("disable_osrm_fallback"):
            chain.append("OSRM")
        return chain

    def isochrone(self, request: AcquisitionRequest) -> AcquisitionResult:
        lat, lon, contours, costing, endpoint, polygons = self._parameters(request.parameters)
        api_payload: dict[str, Any] = {
            "locations": [{"lat": lat, "lon": lon}],
            "costing": costing,
            "contours": [{"time": value} for value in contours],
            "polygons": polygons,
            "denoise": float(request.parameters.get("denoise", 0.25)),
            "generalize": float(request.parameters.get("generalize", 50.0)),
            "show_locations": True,
        }
        chain = self._configured_chain(request)
        metadata: dict[str, Any] = {
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "origin": {"lat": lat, "lon": lon},
            "contours_minutes": contours,
            "costing": costing,
            "polygons": polygons,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "configured_routing_chain": chain,
        }
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                "Would request road-network isochrones using " + " -> ".join(chain or ["no enabled routing engine"]),
                metadata=metadata,
            )
        if not chain:
            raise ProviderError("No isochrone routing engine is enabled")

        attempts: list[dict[str, str]] = []
        response: dict[str, Any] | None = None
        final_url = endpoint
        source_provider = ""
        source_method = ""
        routing_data = ""
        routing_tier = ""
        engine_metadata: dict[str, Any] | None = None

        here_key = self._credential("HERE_API_KEY")
        if here_key and "HERE" in chain:
            try:
                response, final_url, engine_metadata = self.here_client.isochrone(here_key, lat, lon, contours)
                source_provider = "HERE"
                source_method = "native-quality-isoline-planning-mode"
                routing_data = "HERE routing graph"
                routing_tier = "commercial-quality-native"
                attempts.append({"engine": "HERE", "status": "completed"})
            except ProviderError as exc:
                attempts.append({"engine": "HERE", "status": "failed", "detail": str(exc)})

        ors_key = self._credential("OPENROUTESERVICE_API_KEY")
        if response is None and ors_key and "openrouteservice" in chain:
            try:
                response, final_url, engine_metadata = self.ors_client.isochrone(ors_key, lat, lon, contours)
                source_provider = "openrouteservice"
                source_method = "native-isochrone"
                routing_data = "OpenStreetMap-derived openrouteservice graph"
                routing_tier = "managed-native"
                attempts.append({"engine": "openrouteservice", "status": "completed"})
            except ProviderError as exc:
                attempts.append({"engine": "openrouteservice", "status": "failed", "detail": str(exc)})

        if response is None and "Valhalla" in chain:
            try:
                response, final_url = self.client.isochrone(endpoint, api_payload)
                source_provider = "Valhalla"
                source_method = "native-isochrone"
                routing_data = "OpenStreetMap-derived Valhalla graph"
                routing_tier = "public-native"
                engine_metadata = {"provider": "Valhalla", "endpoint": final_url, "method": source_method}
                attempts.append({"engine": "Valhalla", "status": "completed"})
            except ProviderError as exc:
                attempts.append({"engine": "Valhalla", "status": "failed", "detail": str(exc)})

        if response is None and "OSRM" in chain:
            try:
                response, final_url, engine_metadata = self.fallback_client.isochrone(lat, lon, contours)
                source_provider = "OSRM"
                source_method = "radial-sampled-road-network"
                routing_data = "OpenStreetMap-derived OSRM graph"
                routing_tier = "approximate-fallback"
                attempts.append({"engine": "OSRM", "status": "completed"})
            except ProviderError as exc:
                attempts.append({"engine": "OSRM", "status": "failed", "detail": str(exc)})
                raise ProviderError(
                    "All configured isochrone engines failed: "
                    + "; ".join(f"{item['engine']}: {item.get('detail', item['status'])}" for item in attempts),
                    retryable=True,
                ) from exc

        if response is None:
            raise ProviderError(
                "All configured native isochrone engines failed and no approximate fallback is enabled: "
                + "; ".join(f"{item['engine']}: {item.get('detail', item['status'])}" for item in attempts),
                retryable=True,
            )

        first_success_index = next((index for index, item in enumerate(attempts) if item["status"] == "completed"), 0)
        fallback_used = first_success_index > 0 or source_provider == "OSRM"
        payload = {
            "source": {
                "endpoint": final_url,
                "provider": source_provider,
                "routing_data": routing_data,
                "method": source_method,
                "routing_tier": routing_tier,
                "fallback_used": fallback_used,
            },
            "request": api_payload,
            "routing_attempts": attempts,
            "response": response,
        }
        if engine_metadata is not None:
            payload["engine_metadata"] = engine_metadata
        artifact = self._archive(request, payload)
        metadata.update({
            "feature_count": len(response.get("features") or []),
            "routing_engine": source_provider,
            "routing_method": source_method,
            "routing_tier": routing_tier,
            "fallback_used": fallback_used,
            "routing_attempts": attempts,
        })
        if engine_metadata is not None:
            metadata["engine_metadata"] = engine_metadata
        message = f"Archived {source_provider} {source_method} contours for {', '.join(str(x) for x in contours)} minutes"
        if fallback_used:
            message += " after higher-priority routing engine(s) were unavailable"
        return AcquisitionResult("completed", message, [artifact], metadata)
