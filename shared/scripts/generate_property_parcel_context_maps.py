#!/usr/bin/env python3
"""Generate reader-facing parcel context maps from canonical BookWorks AOIs.

The first renderer uses public ArcGIS raster map services so a parcel map can combine
imagery with transparent reference overlays while keeping the BookWorks parcel boundary
as the authoritative highlighted geometry.  Generated SVG and PNG files are derivative
publication assets; the source AOI remains the canonical spatial record.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import html
import json
import math
from pathlib import Path
import shutil
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from convert_svg_to_png import convert_svg_to_png

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import scoped_artifact_root, collection_root  # noqa: E402

ROOT = collection_root()
EARTH_RADIUS_M = 6378137.0
MAX_MERCATOR_LAT = 85.05112878
USER_AGENT = "BookWorks parcel-context-map generator/2"
TIGER_ROADS_SERVICE = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Transportation_LargeScale/MapServer"
DEFAULT_MINIMUM_CONTEXT_M = 180.0
RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a mapping")
    return data


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_path(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def web_mercator(lon: float, lat: float) -> tuple[float, float]:
    lat = max(-MAX_MERCATOR_LAT, min(MAX_MERCATOR_LAT, lat))
    x = EARTH_RADIUS_M * math.radians(lon)
    y = EARTH_RADIUS_M * math.log(math.tan(math.pi / 4.0 + math.radians(lat) / 2.0))
    return x, y


def lonlat_from_web_mercator(x: float, y: float) -> tuple[float, float]:
    lon = math.degrees(x / EARTH_RADIUS_M)
    lat = math.degrees(2.0 * math.atan(math.exp(y / EARTH_RADIUS_M)) - math.pi / 2.0)
    return lon, lat


def geometry_rings(geometry: dict[str, Any]) -> list[list[tuple[float, float]]]:
    kind = geometry.get("type")
    coords = geometry.get("coordinates")
    if kind == "Polygon" and isinstance(coords, list):
        polygons = [coords]
    elif kind == "MultiPolygon" and isinstance(coords, list):
        polygons = coords
    else:
        raise ValueError(f"Unsupported AOI geometry type: {kind!r}")

    result: list[list[tuple[float, float]]] = []
    for polygon in polygons:
        if not isinstance(polygon, list):
            continue
        for ring in polygon:
            if not isinstance(ring, list):
                continue
            parsed: list[tuple[float, float]] = []
            for point in ring:
                if isinstance(point, (list, tuple)) and len(point) >= 2:
                    parsed.append((float(point[0]), float(point[1])))
            if len(parsed) >= 3:
                result.append(parsed)
    if not result:
        raise ValueError("AOI has no usable polygon rings")
    return result


def projected_bounds(rings: list[list[tuple[float, float]]]) -> tuple[float, float, float, float]:
    points = [web_mercator(lon, lat) for ring in rings for lon, lat in ring]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def context_extent(
    bounds: tuple[float, float, float, float],
    *,
    width_px: int,
    height_px: int,
    buffer_ratio: float,
    minimum_buffer_m: float,
) -> tuple[float, float, float, float]:
    xmin, ymin, xmax, ymax = bounds
    parcel_w = max(1.0, xmax - xmin)
    parcel_h = max(1.0, ymax - ymin)
    pad_x = max(minimum_buffer_m, parcel_w * buffer_ratio)
    pad_y = max(minimum_buffer_m, parcel_h * buffer_ratio)
    xmin -= pad_x
    xmax += pad_x
    ymin -= pad_y
    ymax += pad_y

    desired = width_px / height_px
    current = (xmax - xmin) / max(1.0, ymax - ymin)
    cx = (xmin + xmax) / 2.0
    cy = (ymin + ymax) / 2.0
    if current < desired:
        half_w = (ymax - ymin) * desired / 2.0
        xmin, xmax = cx - half_w, cx + half_w
    elif current > desired:
        half_h = (xmax - xmin) / desired / 2.0
        ymin, ymax = cy - half_h, cy + half_h
    return xmin, ymin, xmax, ymax


def parcel_frame_margins_px(
    rings: list[list[tuple[float, float]]],
    extent: tuple[float, float, float, float],
    *,
    width_px: int,
    height_px: int,
) -> dict[str, float]:
    """Measure the closest parcel-outline distance from each raster edge."""
    xmin, ymin, xmax, ymax = extent
    xs: list[float] = []
    ys: list[float] = []
    for ring in rings:
        for lon, lat in ring:
            x, y = web_mercator(lon, lat)
            xs.append((x - xmin) / (xmax - xmin) * width_px)
            ys.append((ymax - y) / (ymax - ymin) * height_px)
    if not xs or not ys:
        raise ValueError("Cannot measure parcel frame margin without geometry points")
    return {
        "left": min(xs),
        "right": width_px - max(xs),
        "top": min(ys),
        "bottom": height_px - max(ys),
    }


def require_safe_parcel_frame(
    rings: list[list[tuple[float, float]]],
    extent: tuple[float, float, float, float],
    *,
    width_px: int,
    height_px: int,
    minimum_margin_px: float = 24.0,
) -> dict[str, float]:
    margins = parcel_frame_margins_px(
        rings, extent, width_px=width_px, height_px=height_px
    )
    if min(margins.values()) < minimum_margin_px:
        raise RuntimeError(
            "Parcel context extent would clip or crowd the authoritative outline: "
            + ", ".join(f"{side}={value:.1f}px" for side, value in margins.items())
        )
    return margins


def export_url(
    service_url: str,
    extent: tuple[float, float, float, float],
    *,
    width_px: int,
    height_px: int,
    transparent: bool,
) -> str:
    params = {
        "bbox": ",".join(f"{value:.3f}" for value in extent),
        "bboxSR": "3857",
        "imageSR": "3857",
        "size": f"{width_px},{height_px}",
        "format": "png32" if transparent else "jpgpng",
        "transparent": "true" if transparent else "false",
        "adjustAspectRatio": "false",
        "f": "image",
    }
    return f"{service_url.rstrip('/')}/export?{urlencode(params)}"


def image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    raise RuntimeError("Map service returned bytes that are not a recognized raster image")


def fetch_url_bytes(
    request: Request,
    *,
    timeout: float,
    retries: int = 3,
    retry_backoff_s: float = 0.75,
) -> tuple[bytes, str]:
    """Fetch a public map/data response with bounded retries for transient service errors."""
    attempts = max(1, int(retries) + 1)
    for attempt in range(attempts):
        try:
            with urlopen(request, timeout=timeout) as response:  # noqa: S310 - configured public endpoints
                data = response.read()
                content_type = str(response.headers.get("Content-Type") or "").lower()
            return data, content_type
        except HTTPError as exc:
            retryable = exc.code in RETRYABLE_HTTP_STATUS
            exc.close()
            if not retryable or attempt >= attempts - 1:
                raise
        except URLError:
            if attempt >= attempts - 1:
                raise
        time.sleep(retry_backoff_s * (2**attempt))
    raise RuntimeError("unreachable retry loop")


def fetch_image(url: str, *, timeout: float = 45.0) -> tuple[bytes, str]:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"})
    data, content_type = fetch_url_bytes(request, timeout=timeout)
    if not data:
        raise RuntimeError(f"Map service returned an empty response: {url}")
    try:
        mime = image_mime(data)
    except RuntimeError as exc:
        preview = data[:160].decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Map service did not return an image ({content_type or 'unknown content type'}): {preview!r}"
        ) from exc
    return data, mime


def fetch_json(url: str, *, timeout: float = 45.0) -> dict[str, Any]:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    payload, _content_type = fetch_url_bytes(request, timeout=timeout)
    if not payload:
        raise RuntimeError(f"JSON service returned an empty response: {url}")
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        preview = payload[:160].decode("utf-8", errors="replace")
        raise RuntimeError(f"JSON service returned invalid JSON: {preview!r}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"JSON service returned unexpected payload: {type(data).__name__}")
    if isinstance(data.get("error"), dict):
        error = data["error"]
        raise RuntimeError(f"JSON service error {error.get('code')}: {error.get('message')}")
    return data


def expanded_bounds(
    bounds: tuple[float, float, float, float], buffer_m: float
) -> tuple[float, float, float, float]:
    xmin, ymin, xmax, ymax = bounds
    return xmin - buffer_m, ymin - buffer_m, xmax + buffer_m, ymax + buffer_m


def ring_segments_xy(
    rings: list[list[tuple[float, float]]],
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for ring in rings:
        points = [web_mercator(lon, lat) for lon, lat in ring]
        for index in range(len(points) - 1):
            if points[index] != points[index + 1]:
                segments.append((points[index], points[index + 1]))
        if len(points) > 2 and points[0] != points[-1]:
            segments.append((points[-1], points[0]))
    return segments


def polygon_centroid_xy(ring: list[tuple[float, float]]) -> tuple[float, float] | None:
    points = [web_mercator(lon, lat) for lon, lat in ring]
    if len(points) < 3:
        return None
    if points[0] != points[-1]:
        points.append(points[0])
    twice_area = 0.0
    cx = 0.0
    cy = 0.0
    for p1, p2 in zip(points, points[1:]):
        cross = p1[0] * p2[1] - p2[0] * p1[1]
        twice_area += cross
        cx += (p1[0] + p2[0]) * cross
        cy += (p1[1] + p2[1]) * cross
    if abs(twice_area) < 1e-9:
        return None
    return cx / (3.0 * twice_area), cy / (3.0 * twice_area)


def point_in_ring_xy(point: tuple[float, float], ring: list[tuple[float, float]]) -> bool:
    x, y = point
    points = [web_mercator(lon, lat) for lon, lat in ring]
    if len(points) < 3:
        return False
    inside = False
    j = len(points) - 1
    for i, (xi, yi) in enumerate(points):
        xj, yj = points[j]
        if (yi > y) != (yj > y):
            x_at_y = (xj - xi) * (y - yi) / ((yj - yi) or 1e-30) + xi
            if x < x_at_y:
                inside = not inside
        j = i
    return inside


def parcel_reference_point(
    rings: list[list[tuple[float, float]]],
) -> tuple[float, float]:
    # Prefer a centroid that lies within the largest ring.  Agricultural parcels are
    # generally simple polygons; fallbacks keep the navigation coordinate on/inside
    # the mapped parcel even for unusual shapes.
    largest = max(rings, key=lambda ring: abs(_signed_ring_area_xy(ring)))
    centroid = polygon_centroid_xy(largest)
    if centroid and point_in_ring_xy(centroid, largest):
        return lonlat_from_web_mercator(*centroid)
    xmin, ymin, xmax, ymax = projected_bounds([largest])
    center = ((xmin + xmax) / 2.0, (ymin + ymax) / 2.0)
    if point_in_ring_xy(center, largest):
        return lonlat_from_web_mercator(*center)
    return largest[0]


def _signed_ring_area_xy(ring: list[tuple[float, float]]) -> float:
    points = [web_mercator(lon, lat) for lon, lat in ring]
    if len(points) < 3:
        return 0.0
    if points[0] != points[-1]:
        points.append(points[0])
    return sum(
        p1[0] * p2[1] - p2[0] * p1[1]
        for p1, p2 in zip(points, points[1:])
    ) / 2.0


def point_to_segment_distance(
    point: tuple[float, float],
    segment: tuple[tuple[float, float], tuple[float, float]],
) -> float:
    px, py = point
    (ax, ay), (bx, by) = segment
    dx = bx - ax
    dy = by - ay
    if dx == 0.0 and dy == 0.0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    qx = ax + t * dx
    qy = ay + t * dy
    return math.hypot(px - qx, py - qy)


def segment_intersection(
    first: tuple[tuple[float, float], tuple[float, float]],
    second: tuple[tuple[float, float], tuple[float, float]],
) -> tuple[float, float] | None:
    (ax, ay), (bx, by) = first
    (cx, cy), (dx, dy) = second
    rx, ry = bx - ax, by - ay
    sx, sy = dx - cx, dy - cy
    denom = rx * sy - ry * sx
    if abs(denom) < 1e-9:
        return None
    qpx, qpy = cx - ax, cy - ay
    t = (qpx * sy - qpy * sx) / denom
    u = (qpx * ry - qpy * rx) / denom
    epsilon = 1e-8
    if -epsilon <= t <= 1.0 + epsilon and -epsilon <= u <= 1.0 + epsilon:
        return ax + t * rx, ay + t * ry
    return None


def segment_distance(
    first: tuple[tuple[float, float], tuple[float, float]],
    second: tuple[tuple[float, float], tuple[float, float]],
) -> float:
    if segment_intersection(first, second) is not None:
        return 0.0
    return min(
        point_to_segment_distance(first[0], second),
        point_to_segment_distance(first[1], second),
        point_to_segment_distance(second[0], first),
        point_to_segment_distance(second[1], first),
    )


def distance_to_parcel(
    point: tuple[float, float],
    parcel_segments: list[tuple[tuple[float, float], tuple[float, float]]],
    rings: list[list[tuple[float, float]]] | None = None,
) -> float:
    if rings and any(point_in_ring_xy(point, ring) for ring in rings):
        return 0.0
    return min(point_to_segment_distance(point, segment) for segment in parcel_segments)


def road_query_url(service_url: str, layer_id: int, extent: tuple[float, float, float, float]) -> str:
    params = {
        "where": "NAME IS NOT NULL",
        "geometry": ",".join(f"{value:.3f}" for value in extent),
        "geometryType": "esriGeometryEnvelope",
        "inSR": "3857",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "NAME,BASENAME,MTFCC",
        "returnGeometry": "true",
        "outSR": "4326",
        "f": "json",
    }
    return f"{service_url.rstrip('/')}/{layer_id}/query?{urlencode(params)}"


def parse_road_features(data: dict[str, Any]) -> list[dict[str, Any]]:
    roads: list[dict[str, Any]] = []
    features = data.get("features")
    if not isinstance(features, list):
        raise RuntimeError("layout/schema changed: road service response is missing a features array")
    for feature in features:
        if not isinstance(feature, dict):
            continue
        attrs = feature.get("attributes") or {}
        name = str(attrs.get("NAME") or attrs.get("BASENAME") or "").strip()
        geometry = feature.get("geometry") or {}
        paths = geometry.get("paths") or []
        if not name or not isinstance(paths, list):
            continue
        segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for path in paths:
            if not isinstance(path, list):
                continue
            points = [
                web_mercator(float(point[0]), float(point[1]))
                for point in path
                if isinstance(point, (list, tuple)) and len(point) >= 2
            ]
            segments.extend(
                (points[i], points[i + 1])
                for i in range(len(points) - 1)
                if points[i] != points[i + 1]
            )
        if segments:
            roads.append(
                {
                    "name": name,
                    "basename": str(attrs.get("BASENAME") or "").strip(),
                    "mtfcc": str(attrs.get("MTFCC") or "").strip(),
                    "segments": segments,
                }
            )
    if features and not roads:
        raise RuntimeError("layout/schema changed: road features lack readable name or path geometry")
    return roads


def road_name_key(name: str) -> str:
    return " ".join(name.upper().replace(".", "").split())


def navigation_reference(
    rings: list[list[tuple[float, float]]],
    *,
    road_service: str = TIGER_ROADS_SERVICE,
    search_buffer_m: float = 8000.0,
    fetcher=fetch_json,
) -> dict[str, Any]:
    lon, lat = parcel_reference_point(rings)
    parcel_segments = ring_segments_xy(rings)
    query_extent = expanded_bounds(projected_bounds(rings), search_buffer_m)
    roads: list[dict[str, Any]] = []
    query_hashes: list[dict[str, Any]] = []
    for layer_id, category in ((0, "primary"), (1, "secondary"), (2, "local")):
        url = road_query_url(road_service, layer_id, query_extent)
        data = fetcher(url)
        layer_roads = parse_road_features(data)
        roads.extend(layer_roads)
        query_hashes.append(
            {
                "layer_id": layer_id,
                "category": category,
                "feature_count": len(layer_roads),
                "response_sha256": sha256_bytes(
                    json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
                ),
            }
        )

    nearest_road: dict[str, Any] | None = None
    road_segments: list[tuple[str, tuple[tuple[float, float], tuple[float, float]], float]] = []
    endpoint_buckets: dict[tuple[int, int], dict[str, Any]] = {}
    snap_m = 2.0
    for road in roads:
        for segment in road["segments"]:
            distance = min(segment_distance(segment, parcel) for parcel in parcel_segments)
            road_segments.append((road["name"], segment, distance))
            if nearest_road is None or distance < nearest_road["distance_m"]:
                nearest_road = {"name": road["name"], "distance_m": distance}
            for endpoint in segment:
                key = (round(endpoint[0] / snap_m), round(endpoint[1] / snap_m))
                bucket = endpoint_buckets.setdefault(
                    key, {"points": [], "names": {}}
                )
                bucket["points"].append(endpoint)
                bucket["names"][road_name_key(road["name"])] = road["name"]

    nearest_intersection: dict[str, Any] | None = None
    for bucket in endpoint_buckets.values():
        names = sorted(bucket["names"].values(), key=lambda value: value.casefold())
        if len(names) < 2:
            continue
        xs = [point[0] for point in bucket["points"]]
        ys = [point[1] for point in bucket["points"]]
        point = (sum(xs) / len(xs), sum(ys) / len(ys))
        distance = distance_to_parcel(point, parcel_segments, rings)
        if nearest_intersection is None or distance < nearest_intersection["distance_m"]:
            int_lon, int_lat = lonlat_from_web_mercator(*point)
            nearest_intersection = {
                "label": f"{names[0]} & {names[1]}",
                "longitude": int_lon,
                "latitude": int_lat,
                "distance_m": distance,
            }

    # TIGER lines are normally segmented at named-road intersections.  As a bounded
    # fallback for non-topological crossings, test only the road segments nearest the
    # parcel rather than performing an unbounded O(n²) comparison across the query area.
    if nearest_intersection is None:
        nearby = sorted(road_segments, key=lambda row: row[2])[:150]
        for index, (name_a, segment_a, _) in enumerate(nearby):
            key_a = road_name_key(name_a)
            ax1, ay1 = segment_a[0]
            ax2, ay2 = segment_a[1]
            min_ax, max_ax = sorted((ax1, ax2))
            min_ay, max_ay = sorted((ay1, ay2))
            for name_b, segment_b, _ in nearby[index + 1 :]:
                if key_a == road_name_key(name_b):
                    continue
                bx1, by1 = segment_b[0]
                bx2, by2 = segment_b[1]
                min_bx, max_bx = sorted((bx1, bx2))
                min_by, max_by = sorted((by1, by2))
                if max_ax + 1.0 < min_bx or max_bx + 1.0 < min_ax or max_ay + 1.0 < min_by or max_by + 1.0 < min_ay:
                    continue
                point = segment_intersection(segment_a, segment_b)
                if point is None:
                    continue
                distance = distance_to_parcel(point, parcel_segments, rings)
                if nearest_intersection is None or distance < nearest_intersection["distance_m"]:
                    int_lon, int_lat = lonlat_from_web_mercator(*point)
                    names = sorted((name_a, name_b), key=lambda value: value.casefold())
                    nearest_intersection = {
                        "label": f"{names[0]} & {names[1]}",
                        "longitude": int_lon,
                        "latitude": int_lat,
                        "distance_m": distance,
                    }

    result: dict[str, Any] = {
        "parcel_reference": {
            "longitude": lon,
            "latitude": lat,
            "label": "representative point within mapped parcel",
        },
        "road_source": {
            "service": road_service,
            "source": "U.S. Census Bureau TIGERweb Transportation",
            "retrieved_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "queries": query_hashes,
        },
    }
    if nearest_road:
        result["nearest_named_road"] = {
            "name": nearest_road["name"],
            "distance_m": round(float(nearest_road["distance_m"]), 1),
            "distance_ft": round(float(nearest_road["distance_m"]) * 3.280839895),
        }
    if nearest_intersection:
        result["nearest_mapped_intersection"] = {
            **nearest_intersection,
            "longitude": round(float(nearest_intersection["longitude"]), 7),
            "latitude": round(float(nearest_intersection["latitude"]), 7),
            "distance_m": round(float(nearest_intersection["distance_m"]), 1),
            "distance_ft": round(float(nearest_intersection["distance_m"]) * 3.280839895),
        }
    return result


def navigation_line(navigation: dict[str, Any]) -> str:
    point = navigation.get("parcel_reference") or {}
    lat = point.get("latitude")
    lon = point.get("longitude")
    gps = ""
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        gps = f"GPS {float(lat):.6f}, {float(lon):.6f}"
    intersection = navigation.get("nearest_mapped_intersection") or {}
    if intersection.get("label"):
        distance = format_distance(float(intersection.get("distance_m") or 0.0))
        return f"{gps} · near {intersection['label']} ({distance} from parcel)" if gps else f"Near {intersection['label']} ({distance} from parcel)"
    road = navigation.get("nearest_named_road") or {}
    if road.get("name"):
        distance = format_distance(float(road.get("distance_m") or 0.0))
        return f"{gps} · nearest mapped road {road['name']} ({distance})" if gps else f"Nearest mapped road {road['name']} ({distance})"
    return gps


def raster_suffix(mime: str) -> str:
    return {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/gif": ".gif",
    }.get(mime, ".img")


def write_raster(path_stem: Path, payload: tuple[bytes, str]) -> Path:
    data, mime = payload
    path = path_stem.with_suffix(raster_suffix(mime))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def svg_path_for_rings(
    rings: list[list[tuple[float, float]]],
    extent: tuple[float, float, float, float],
    *,
    width_px: int,
    height_px: int,
    y_offset: int,
) -> str:
    xmin, ymin, xmax, ymax = extent
    sx = width_px / (xmax - xmin)
    sy = height_px / (ymax - ymin)
    chunks: list[str] = []
    for ring in rings:
        coords: list[str] = []
        for lon, lat in ring:
            x, y = web_mercator(lon, lat)
            px = (x - xmin) * sx
            py = y_offset + height_px - (y - ymin) * sy
            coords.append(f"{px:.2f},{py:.2f}")
        if coords:
            chunks.append("M " + " L ".join(coords) + " Z")
    return " ".join(chunks)


def nice_scale_distance(map_width_m: float) -> float:
    target = max(1.0, map_width_m * 0.16)
    power = 10 ** math.floor(math.log10(target))
    scaled = target / power
    if scaled >= 5:
        nice = 5
    elif scaled >= 2:
        nice = 2
    else:
        nice = 1
    return nice * power


def format_distance(distance_m: float) -> str:
    feet = distance_m * 3.280839895
    if feet >= 5280:
        return f"{feet / 5280:.1f} mi"
    if feet >= 1000:
        return f"{feet:,.0f} ft"
    return f"{feet:.0f} ft"


def property_subtitle(property_record: dict[str, Any]) -> str:
    facts = property_record.get("facts") or {}
    county = facts.get("county") or ""
    state = facts.get("state") or ""
    parcel = str(facts.get("parcel_number") or "")
    acres = facts.get("gross_acres")
    bits = [f"{county} County, {state}" if county and state else county or state]
    if parcel:
        bits.append(f"Parcel {parcel}")
    if isinstance(acres, (int, float)):
        bits.append(f"{float(acres):,.3f}".rstrip("0").rstrip(".") + " acres")
    return " · ".join(bit for bit in bits if bit)


def render_svg(
    *,
    title: str,
    subtitle: str,
    navigation_text: str,
    rings: list[list[tuple[float, float]]],
    extent: tuple[float, float, float, float],
    imagery_href: str,
    reference_hrefs: list[str],
    width_px: int,
    map_height_px: int,
    attribution: str,
    font_family: str = "sans-serif",
) -> str:
    header_h = 142
    footer_h = 48
    total_h = header_h + map_height_px + footer_h
    path = svg_path_for_rings(
        rings, extent, width_px=width_px, height_px=map_height_px, y_offset=header_h
    )
    ff = html.escape(font_family, quote=True)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_px}" height="{total_h}" viewBox="0 0 {width_px} {total_h}">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="42" y="40" font-family="{ff}" font-size="30" font-weight="700" fill="#111">{html.escape(title)}</text>',
        f'<text x="42" y="75" font-family="{ff}" font-size="18" fill="#444">{html.escape(subtitle)}</text>',
        f'<text x="42" y="108" font-family="{ff}" font-size="17" font-weight="700" fill="#222">{html.escape(navigation_text)}</text>',
        f'<text x="42" y="132" font-family="{ff}" font-size="13" fill="#555">Navigation coordinates and road references are orientation aids, not legal access or entrance locations.</text>',
        f'<image x="0" y="{header_h}" width="{width_px}" height="{map_height_px}" preserveAspectRatio="none" href="{html.escape(imagery_href, quote=True)}"/>',
    ]
    for href in reference_hrefs:
        parts.append(
            f'<image x="0" y="{header_h}" width="{width_px}" height="{map_height_px}" preserveAspectRatio="none" href="{html.escape(href, quote=True)}"/>'
        )

    parts.extend(
        [
            f'<path d="{path}" fill="#ffe66d" fill-opacity="0.10" stroke="white" stroke-opacity="0.92" stroke-width="9" stroke-linejoin="round" fill-rule="evenodd"/>',
            f'<path d="{path}" fill="#ffe66d" fill-opacity="0.10" stroke="#ffd000" stroke-width="4" stroke-linejoin="round" fill-rule="evenodd"/>',
            f'<rect x="{width_px - 103}" y="{header_h + 28}" width="62" height="62" rx="8" fill="white" fill-opacity="0.78"/>',
            f'<text x="{width_px - 72}" y="{header_h + 52}" text-anchor="middle" font-family="{ff}" font-size="18" font-weight="700">N</text>',
            f'<text x="{width_px - 72}" y="{header_h + 82}" text-anchor="middle" font-family="{ff}" font-size="31">↑</text>',
        ]
    )

    map_width_m = extent[2] - extent[0]
    distance = nice_scale_distance(map_width_m)
    scale_px = distance / map_width_m * width_px
    x0 = 48
    y0 = header_h + map_height_px - 42
    parts.extend(
        [
            f'<rect x="{x0 - 14}" y="{y0 - 37}" width="{scale_px + 28:.1f}" height="54" rx="6" fill="white" fill-opacity="0.76"/>',
            f'<line x1="{x0}" y1="{y0}" x2="{x0 + scale_px:.1f}" y2="{y0}" stroke="#111" stroke-width="5"/>',
            f'<line x1="{x0}" y1="{y0 - 8}" x2="{x0}" y2="{y0 + 8}" stroke="#111" stroke-width="3"/>',
            f'<line x1="{x0 + scale_px:.1f}" y1="{y0 - 8}" x2="{x0 + scale_px:.1f}" y2="{y0 + 8}" stroke="#111" stroke-width="3"/>',
            f'<text x="{x0}" y="{y0 - 14}" font-family="{ff}" font-size="16" font-weight="700">{html.escape(format_distance(distance))}</text>',
            f'<text x="42" y="{total_h - 16}" font-family="{ff}" font-size="13" fill="#444">{html.escape(attribution)}</text>',
            '</svg>',
        ]
    )
    return "\n".join(parts)


def overview_extent(
    all_rings: list[list[tuple[float, float]]],
    *,
    width_px: int,
    height_px: int,
    buffer_ratio: float,
    minimum_buffer_m: float,
) -> tuple[float, float, float, float]:
    return context_extent(
        projected_bounds(all_rings),
        width_px=width_px,
        height_px=height_px,
        buffer_ratio=buffer_ratio,
        minimum_buffer_m=minimum_buffer_m,
    )


def marker_xy(
    lon: float,
    lat: float,
    extent: tuple[float, float, float, float],
    *,
    width_px: int,
    height_px: int,
    y_offset: int,
) -> tuple[float, float]:
    xmin, ymin, xmax, ymax = extent
    x, y = web_mercator(lon, lat)
    px = (x - xmin) / (xmax - xmin) * width_px
    py = y_offset + height_px - (y - ymin) / (ymax - ymin) * height_px
    return px, py


def render_overview_svg(
    *,
    title: str,
    subtitle: str,
    parcels: list[dict[str, Any]],
    extent: tuple[float, float, float, float],
    basemap_href: str,
    width_px: int,
    map_height_px: int,
    attribution: str,
    font_family: str = "sans-serif",
) -> str:
    header_h = 102
    columns = 2
    rows = max(1, math.ceil(len(parcels) / columns))
    legend_h = rows * 34 + 46
    footer_h = 42
    total_h = header_h + map_height_px + legend_h + footer_h
    ff = html.escape(font_family, quote=True)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_px}" height="{total_h}" viewBox="0 0 {width_px} {total_h}">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="42" y="40" font-family="{ff}" font-size="30" font-weight="700" fill="#111">{html.escape(title)}</text>',
        f'<text x="42" y="74" font-family="{ff}" font-size="18" fill="#444">{html.escape(subtitle)}</text>',
        f'<image x="0" y="{header_h}" width="{width_px}" height="{map_height_px}" preserveAspectRatio="none" href="{html.escape(basemap_href, quote=True)}"/>',
    ]
    for parcel in parcels:
        path = svg_path_for_rings(
            parcel["rings"], extent, width_px=width_px, height_px=map_height_px, y_offset=header_h
        )
        parts.extend(
            [
                f'<path d="{path}" fill="#ffe66d" fill-opacity="0.14" stroke="white" stroke-opacity="0.95" stroke-width="8" stroke-linejoin="round" fill-rule="evenodd"/>',
                f'<path d="{path}" fill="#ffe66d" fill-opacity="0.14" stroke="#ffd000" stroke-width="4" stroke-linejoin="round" fill-rule="evenodd"/>',
            ]
        )
        lon, lat = parcel["reference_point"]
        px, py = marker_xy(lon, lat, extent, width_px=width_px, height_px=map_height_px, y_offset=header_h)
        number = int(parcel["map_number"])
        parts.extend(
            [
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="20" fill="white" fill-opacity="0.92" stroke="#111" stroke-width="3"/>',
                f'<text x="{px:.1f}" y="{py + 7:.1f}" text-anchor="middle" font-family="{ff}" font-size="20" font-weight="700" fill="#111">{number}</text>',
            ]
        )

    legend_top = header_h + map_height_px + 30
    col_width = width_px / columns
    for index, parcel in enumerate(parcels):
        column = index // rows
        row = index % rows
        x = 44 + column * col_width
        y = legend_top + row * 34
        label = f"{parcel['map_number']}. {parcel['legend_label']}"
        parts.append(
            f'<text x="{x:.1f}" y="{y}" font-family="{ff}" font-size="17" fill="#222">{html.escape(label)}</text>'
        )
    parts.extend(
        [
            f'<text x="42" y="{total_h - 14}" font-family="{ff}" font-size="13" fill="#444">{html.escape(attribution)}</text>',
            '</svg>',
        ]
    )
    return "\n".join(parts)


def resolve_config(book_dir: Path, config_arg: Path | None) -> Path:
    if config_arg:
        path = config_arg if config_arg.is_absolute() else ROOT / config_arg
    else:
        path = book_dir / "parcel-maps.yml"
    if not path.is_file():
        raise FileNotFoundError(f"Missing parcel map config: {path}")
    return path


def resolve_artifact_root(
    explicit: Path | None,
    *,
    local_config: Path | None = None,
) -> Path:
    """Resolve generated-artifact storage with CLI override before local config."""
    if explicit is not None:
        return explicit.expanduser()

    config_path = local_config or (ROOT / ".bookworks.local.yml")
    config_path = config_path.expanduser()
    if not config_path.is_absolute():
        config_path = ROOT / config_path
    if not config_path.is_file():
        raise ValueError(
            "No artifact root was provided and .bookworks.local.yml is unavailable; "
            "set top-level artifact_root or pass an explicit archive root"
        )

    local = load_yaml(config_path)
    raw = scoped_artifact_root(local, ROOT)
    if not str(raw or "").strip():
        if str(local.get("artifacts_root") or "").strip():
            raise ValueError(
                f"{config_path} uses artifacts_root; rename it to artifact_root (singular)"
            )
        raise ValueError(
            f"{config_path} does not define top-level artifact_root; "
            "configure it or pass an explicit archive root"
        )
    return Path(str(raw)).expanduser()


def validate_map_record(record: dict[str, Any]) -> None:
    for key in ("id", "property_id", "aoi_id"):
        if not str(record.get(key) or "").strip():
            raise ValueError(f"Parcel map record is missing {key}: {record!r}")


def map_legend_label(record: dict[str, Any], property_record: dict[str, Any]) -> str:
    configured = str(record.get("legend_label") or "").strip()
    if configured:
        return configured
    facts = property_record.get("facts") or {}
    county = str(facts.get("county") or "").strip()
    state = str(facts.get("state") or "").strip()
    parcel = str(facts.get("parcel_number") or record.get("property_id") or "").strip()
    acres = facts.get("gross_acres")
    locality = f"{county}, {state}" if county and state else county or state
    parts = [locality, f"parcel {parcel}" if parcel else ""]
    if isinstance(acres, (int, float)):
        parts.append(f"{float(acres):,.2f}".rstrip("0").rstrip(".") + " ac")
    return " · ".join(part for part in parts if part)


def archive_directory(book_dir: Path, archive_root: Path) -> Path:
    book = load_yaml(book_dir / "book.yml")
    version = str(book.get("version") or "unversioned")
    publication_id = str(book.get("slug") or book_dir.name)
    return archive_root.expanduser() / "property-maps" / publication_id / version


def archive_generated_maps(book_dir: Path, config_path: Path, archive_root: Path) -> dict[str, Any]:
    config = load_yaml(config_path)
    defaults = config.get("defaults") or {}
    output_dir = book_dir / str(defaults.get("output_directory", "assets/maps/parcel-context"))
    manifest = output_dir / "parcel-context-map-manifest.yml"
    if not manifest.is_file():
        raise FileNotFoundError(f"Generate parcel maps before archiving: {manifest}")
    destination = archive_directory(book_dir, archive_root)
    destination.mkdir(parents=True, exist_ok=True)
    copied: list[dict[str, Any]] = []
    for path in sorted(output_dir.glob("*.png")) + [manifest]:
        if not path.is_file():
            continue
        target = destination / path.name
        shutil.copy2(path, target)
        copied.append(
            {
                "name": path.name,
                "sha256": sha256_path(target),
                "destination": str(target),
            }
        )
    if not any(row["name"].endswith(".png") for row in copied):
        raise RuntimeError(f"No generated PNG maps found in {output_dir}")
    return {
        "record_type": "parcel_context_map_archive",
        "publication_id": str(config.get("publication_id") or book_dir.name),
        "archive_directory": str(destination),
        "file_count": len(copied),
        "files": copied,
    }


def materialize_generated_maps(book_dir: Path, config_path: Path, archive_root: Path) -> dict[str, Any]:
    config = load_yaml(config_path)
    defaults = config.get("defaults") or {}
    output_dir = book_dir / str(defaults.get("output_directory", "assets/maps/parcel-context"))
    source = archive_directory(book_dir, archive_root)
    if not source.is_dir():
        raise FileNotFoundError(f"Archived parcel-map directory does not exist: {source}")
    output_dir.mkdir(parents=True, exist_ok=True)
    source_manifest = source / "parcel-context-map-manifest.yml"
    expected_hashes: dict[str, str] = {}
    if source_manifest.is_file():
        archived_manifest = load_yaml(source_manifest)
        for row in archived_manifest.get("maps") or []:
            if isinstance(row, dict) and row.get("png") and row.get("png_sha256"):
                expected_hashes[Path(str(row["png"])).name] = str(row["png_sha256"])
        overview_row = archived_manifest.get("overview") or {}
        if isinstance(overview_row, dict) and overview_row.get("png") and overview_row.get("png_sha256"):
            expected_hashes[Path(str(overview_row["png"])).name] = str(overview_row["png_sha256"])

    copied: list[dict[str, Any]] = []
    for path in sorted(source.glob("*.png")):
        digest = sha256_path(path)
        expected = expected_hashes.get(path.name)
        if expected and digest != expected:
            raise RuntimeError(
                f"Archived parcel map hash mismatch for {path.name}: expected {expected}, got {digest}"
            )
        target = output_dir / path.name
        shutil.copy2(path, target)
        copied.append(
            {
                "name": path.name,
                "sha256": digest,
                "source": str(path),
                "materialized": (
                    target.relative_to(ROOT).as_posix()
                    if target.is_relative_to(ROOT)
                    else str(target)
                ),
            }
        )
    if source_manifest.is_file():
        shutil.copy2(source_manifest, output_dir / source_manifest.name)
    if not copied:
        raise RuntimeError(f"No archived PNG maps found in {source}")
    return {
        "record_type": "parcel_context_map_materialization",
        "publication_id": str(config.get("publication_id") or book_dir.name),
        "archive_directory": str(source),
        "file_count": len(copied),
        "files": copied,
    }


def generate(book_dir: Path, config_path: Path, *, only: str | None, dry_run: bool, force: bool) -> dict[str, Any]:
    config = load_yaml(config_path)
    defaults = config.get("defaults") or {}
    maps = config.get("maps") or []
    overview = config.get("overview") or {}
    if not isinstance(maps, list):
        raise ValueError(f"{config_path}: maps must be a list")
    if overview and not isinstance(overview, dict):
        raise ValueError(f"{config_path}: overview must be a mapping")

    width_px = int(defaults.get("width_px", 1600))
    map_height_px = int(defaults.get("map_height_px", 1000))
    buffer_ratio = float(defaults.get("context_buffer_ratio", 0.30))
    minimum_buffer_m = float(defaults.get("minimum_context_m", DEFAULT_MINIMUM_CONTEXT_M))
    output_dir = book_dir / str(defaults.get("output_directory", "assets/maps/parcel-context"))
    font_family = str(defaults.get("font_family") or "sans-serif")
    retain_svg = bool(defaults.get("retain_svg", False))
    if retain_svg:
        raise ValueError(
            f"{config_path}: retain_svg=true is not supported by arcgis-raster-export-v1; "
            "the SVG is a temporary render artifact and the publication asset is PNG"
        )
    publication_id = str(config.get("publication_id") or book_dir.name)
    intermediate_dir = ROOT / "build" / "parcel-context-maps" / publication_id
    imagery_service = str(defaults.get("imagery_service") or "")
    reference_services = [str(x) for x in (defaults.get("reference_services") or [])]
    attribution = str(defaults.get("attribution") or "")
    navigation_cfg = defaults.get("navigation") or {}
    if not isinstance(navigation_cfg, dict):
        raise ValueError(f"{config_path}: defaults.navigation must be a mapping")
    road_service = str(navigation_cfg.get("road_service") or TIGER_ROADS_SERVICE)
    road_search_buffer_m = float(navigation_cfg.get("search_buffer_m", 8000.0))
    if not imagery_service:
        raise ValueError(f"{config_path}: defaults.imagery_service is required")
    if not reference_services:
        raise ValueError(f"{config_path}: defaults.reference_services must contain at least one service")

    selected = []
    numbers: set[int] = set()
    for raw in maps:
        if not isinstance(raw, dict):
            raise ValueError(f"{config_path}: every map entry must be a mapping")
        validate_map_record(raw)
        number = int(raw.get("map_number") or 0)
        if number <= 0 or number in numbers:
            raise ValueError(f"{config_path}: map {raw['id']} must have a unique positive map_number")
        numbers.add(number)
        if only and raw["id"] != only:
            continue
        selected.append(raw)
    if only and not selected:
        raise ValueError(f"Unknown parcel map id: {only}")

    report: dict[str, Any] = {
        "record_type": "parcel_context_map_generation",
        "publication_id": publication_id,
        "config_path": config_path.relative_to(ROOT).as_posix(),
        "renderer": config.get("renderer", "arcgis-raster-export-v1"),
        "dry_run": dry_run,
        "map_count": len(selected),
        "maps": [],
    }
    if overview and not only:
        report["overview"] = {
            "id": str(overview.get("id") or "portfolio-overview"),
            "disposition": "would_generate" if dry_run else "pending",
        }
    if dry_run:
        for record in selected:
            report["maps"].append(
                {
                    "id": record["id"],
                    "map_number": int(record["map_number"]),
                    "property_id": record["property_id"],
                    "aoi_id": record["aoi_id"],
                    "disposition": "would_generate",
                }
            )
        return report

    output_dir.mkdir(parents=True, exist_ok=True)
    overview_parcels: list[dict[str, Any]] = []
    for record in sorted(selected, key=lambda row: int(row["map_number"])):
        map_id = str(record["id"])
        map_number = int(record["map_number"])
        property_id = str(record["property_id"])
        aoi_id = str(record["aoi_id"])
        output_stem = str(record.get("output_stem") or map_id)
        png_path = output_dir / f"{output_stem}.png"

        property_path = ROOT / "catalogs" / "property-index" / f"{property_id}.yml"
        aoi_path = ROOT / "catalogs" / "areas-of-interest" / f"{aoi_id}.yml"
        property_record = load_yaml(property_path)
        aoi_record = load_yaml(aoi_path)
        rings = geometry_rings(aoi_record.get("geometry") or {})
        reference_point = parcel_reference_point(rings)
        overview_parcels.append(
            {
                "map_number": map_number,
                "id": map_id,
                "rings": rings,
                "reference_point": reference_point,
                "legend_label": map_legend_label(record, property_record),
            }
        )

        navigation = navigation_reference(
            rings,
            road_service=str(record.get("road_service") or road_service),
            search_buffer_m=float(record.get("road_search_buffer_m", road_search_buffer_m)),
        )

        if png_path.exists() and not force:
            row = {
                "id": map_id,
                "map_number": map_number,
                "property_id": property_id,
                "aoi_id": aoi_id,
                "png": png_path.relative_to(ROOT).as_posix(),
                "png_sha256": sha256_path(png_path),
                "navigation": navigation,
                "disposition": "existing",
            }
            report["maps"].append(row)
            continue

        extent = context_extent(
            projected_bounds(rings),
            width_px=width_px,
            height_px=map_height_px,
            buffer_ratio=float(record.get("context_buffer_ratio", buffer_ratio)),
            minimum_buffer_m=float(record.get("minimum_context_m", minimum_buffer_m)),
        )
        frame_margins = require_safe_parcel_frame(
            rings, extent, width_px=width_px, height_px=map_height_px
        )
        imagery_url = export_url(
            imagery_service,
            extent,
            width_px=width_px,
            height_px=map_height_px,
            transparent=False,
        )
        imagery = fetch_image(imagery_url)
        map_work_dir = intermediate_dir / output_stem
        map_work_dir.mkdir(parents=True, exist_ok=True)
        imagery_path = write_raster(map_work_dir / "imagery", imagery)
        reference_paths: list[Path] = []
        reference_hashes: list[dict[str, str]] = []
        for service in reference_services:
            url = export_url(
                service,
                extent,
                width_px=width_px,
                height_px=map_height_px,
                transparent=True,
            )
            payload = fetch_image(url)
            reference_path = write_raster(
                map_work_dir / f"reference-{len(reference_paths) + 1}", payload
            )
            reference_paths.append(reference_path)
            reference_hashes.append({"service": service, "sha256": sha256_bytes(payload[0])})

        base_title = str(record.get("title") or property_record.get("title") or map_id)
        title = f"Parcel {map_number} · {base_title}"
        subtitle = str(record.get("subtitle") or property_subtitle(property_record))
        svg = render_svg(
            title=title,
            subtitle=subtitle,
            navigation_text=navigation_line(navigation),
            rings=rings,
            extent=extent,
            imagery_href=str(imagery_path.resolve()),
            reference_hrefs=[str(path.resolve()) for path in reference_paths],
            width_px=width_px,
            map_height_px=map_height_px,
            attribution=attribution,
            font_family=font_family,
        )
        svg_path = map_work_dir / f"{output_stem}.svg"
        svg_path.write_text(svg, encoding="utf-8")
        convert_svg_to_png(svg_path, png_path, width=width_px)

        lon_min, lat_min = lonlat_from_web_mercator(extent[0], extent[1])
        lon_max, lat_max = lonlat_from_web_mercator(extent[2], extent[3])
        report["maps"].append(
            {
                "id": map_id,
                "map_number": map_number,
                "property_id": property_id,
                "aoi_id": aoi_id,
                "png": png_path.relative_to(ROOT).as_posix(),
                "png_sha256": sha256_path(png_path),
                "extent_wgs84": [lon_min, lat_min, lon_max, lat_max],
                "parcel_frame_margin_px": {
                    side: round(value, 1) for side, value in frame_margins.items()
                },
                "navigation": navigation,
                "imagery": {"service": imagery_service, "sha256": sha256_bytes(imagery[0])},
                "references": reference_hashes,
                "svg_retained": False,
                "disposition": "generated",
            }
        )

    if overview and not only:
        overview_id = str(overview.get("id") or "portfolio-overview")
        overview_stem = str(overview.get("output_stem") or overview_id)
        overview_png = output_dir / f"{overview_stem}.png"
        overview_width = int(overview.get("width_px") or 1800)
        overview_height = int(overview.get("map_height_px") or 1050)
        all_rings = [ring for parcel in overview_parcels for ring in parcel["rings"]]
        extent = overview_extent(
            all_rings,
            width_px=overview_width,
            height_px=overview_height,
            buffer_ratio=float(overview.get("context_buffer_ratio", 0.08)),
            minimum_buffer_m=float(overview.get("minimum_context_m", 12000.0)),
        )
        basemap_service = str(
            overview.get("basemap_service")
            or "https://services.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer"
        )
        basemap_url = export_url(
            basemap_service,
            extent,
            width_px=overview_width,
            height_px=overview_height,
            transparent=False,
        )
        basemap = fetch_image(basemap_url)
        work_dir = intermediate_dir / overview_stem
        work_dir.mkdir(parents=True, exist_ok=True)
        basemap_path = write_raster(work_dir / "basemap", basemap)
        svg = render_overview_svg(
            title=str(overview.get("title") or "Property Portfolio Overview"),
            subtitle=str(
                overview.get("subtitle")
                or "Numbered parcel locations provide regional context for the individual satellite maps."
            ),
            parcels=sorted(overview_parcels, key=lambda row: int(row["map_number"])),
            extent=extent,
            basemap_href=str(basemap_path.resolve()),
            width_px=overview_width,
            map_height_px=overview_height,
            attribution=str(
                overview.get("attribution")
                or "Reference basemap: Esri and contributing data providers. Parcel outlines: cited county/state GIS sources."
            ),
            font_family=font_family,
        )
        svg_path = work_dir / f"{overview_stem}.svg"
        svg_path.write_text(svg, encoding="utf-8")
        convert_svg_to_png(svg_path, overview_png, width=overview_width)
        lon_min, lat_min = lonlat_from_web_mercator(extent[0], extent[1])
        lon_max, lat_max = lonlat_from_web_mercator(extent[2], extent[3])
        report["overview"] = {
            "id": overview_id,
            "png": overview_png.relative_to(ROOT).as_posix(),
            "png_sha256": sha256_path(overview_png),
            "extent_wgs84": [lon_min, lat_min, lon_max, lat_max],
            "basemap": {"service": basemap_service, "sha256": sha256_bytes(basemap[0])},
            "parcel_numbers": [
                {"map_number": row["map_number"], "id": row["id"]}
                for row in sorted(overview_parcels, key=lambda row: int(row["map_number"]))
            ],
            "disposition": "generated",
        }

    report["maps"] = sorted(report["maps"], key=lambda row: int(row.get("map_number") or 0))
    manifest_path = output_dir / "parcel-context-map-manifest.yml"
    report["manifest"] = manifest_path.relative_to(ROOT).as_posix()
    manifest_path.write_text(
        yaml.safe_dump(report, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book", required=True, type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--only")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--archive-root", type=Path)
    parser.add_argument("--archive-only", action="store_true")
    parser.add_argument("--materialize-from", type=Path)
    parser.add_argument("--materialize-only", action="store_true")
    parser.add_argument("--local-config", type=Path, default=ROOT / ".bookworks.local.yml")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()

    book_dir = args.book if args.book.is_absolute() else ROOT / args.book
    config_path = resolve_config(book_dir, args.config)
    if args.archive_only:
        try:
            archive_root = resolve_artifact_root(args.archive_root, local_config=args.local_config)
        except ValueError as exc:
            parser.error(str(exc))
        report = archive_generated_maps(book_dir, config_path, archive_root)
    elif args.materialize_only or args.materialize_from:
        try:
            materialize_root = resolve_artifact_root(
                args.materialize_from, local_config=args.local_config
            )
        except ValueError as exc:
            parser.error(str(exc))
        report = materialize_generated_maps(book_dir, config_path, materialize_root)
    else:
        report = generate(book_dir, config_path, only=args.only, dry_run=args.dry_run, force=args.force)
        if args.archive_root and not args.dry_run:
            report["archive"] = archive_generated_maps(book_dir, config_path, args.archive_root)

    rendered = json.dumps(report, indent=2)
    print(rendered)
    if args.json_out:
        path = args.json_out.expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered + "\n", encoding="utf-8")
        print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
