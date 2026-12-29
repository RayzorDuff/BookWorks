#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from .base import ProviderError

SUPPORTED_GEOMETRY_TYPES = {"Point", "Polygon", "MultiPolygon"}


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def geometry_sha256(geometry: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(geometry).encode("utf-8")).hexdigest()


def validate_geojson_geometry(geometry: Any) -> dict[str, Any]:
    if not isinstance(geometry, dict):
        raise ProviderError("Geometry must be a GeoJSON mapping")
    geometry_type = geometry.get("type")
    if geometry_type not in SUPPORTED_GEOMETRY_TYPES:
        raise ProviderError(
            f"Unsupported geometry type {geometry_type!r}; supported: {', '.join(sorted(SUPPORTED_GEOMETRY_TYPES))}"
        )
    coordinates = geometry.get("coordinates")
    if coordinates is None:
        raise ProviderError("GeoJSON geometry requires coordinates")

    def point(value: Any) -> bool:
        return (
            isinstance(value, (list, tuple))
            and len(value) >= 2
            and all(isinstance(v, (int, float)) and math.isfinite(v) for v in value[:2])
        )

    if geometry_type == "Point":
        if not point(coordinates):
            raise ProviderError("Point coordinates must contain finite x/y values")
    elif geometry_type == "Polygon":
        if not isinstance(coordinates, list) or not coordinates:
            raise ProviderError("Polygon coordinates must contain at least one ring")
        for ring in coordinates:
            if not isinstance(ring, list) or len(ring) < 4 or not all(point(v) for v in ring):
                raise ProviderError("Polygon rings must contain at least four coordinate pairs")
            if ring[0][:2] != ring[-1][:2]:
                raise ProviderError("Polygon rings must be closed")
    elif geometry_type == "MultiPolygon":
        if not isinstance(coordinates, list) or not coordinates:
            raise ProviderError("MultiPolygon coordinates must contain at least one polygon")
        for polygon in coordinates:
            validate_geojson_geometry({"type": "Polygon", "coordinates": polygon})
    return geometry


def geometry_bounds(geometry: dict[str, Any]) -> tuple[float, float, float, float]:
    validate_geojson_geometry(geometry)
    values: list[tuple[float, float]] = []

    def collect(value: Any) -> None:
        if (
            isinstance(value, (list, tuple))
            and len(value) >= 2
            and isinstance(value[0], (int, float))
            and isinstance(value[1], (int, float))
        ):
            values.append((float(value[0]), float(value[1])))
            return
        if isinstance(value, (list, tuple)):
            for child in value:
                collect(child)

    collect(geometry["coordinates"])
    if not values:
        raise ProviderError("Geometry does not contain coordinate pairs")
    xs = [v[0] for v in values]
    ys = [v[1] for v in values]
    return min(xs), min(ys), max(xs), max(ys)


def bbox_geojson(bounds: tuple[float, float, float, float]) -> dict[str, Any]:
    xmin, ymin, xmax, ymax = bounds
    if xmin > xmax or ymin > ymax:
        raise ProviderError("Bounding box minimums must not exceed maximums")
    return {
        "type": "Polygon",
        "coordinates": [[
            [xmin, ymin], [xmax, ymin], [xmax, ymax], [xmin, ymax], [xmin, ymin]
        ]],
    }


def geojson_to_esri_polygon(geometry: dict[str, Any], *, wkid: int = 4326) -> dict[str, Any]:
    """Convert a GeoJSON Polygon/MultiPolygon to ArcGIS polygon JSON.

    ArcGIS polygon rings use clockwise exteriors and counter-clockwise holes.
    GeoJSON does not require a particular winding order, so normalize it here
    before sending exact AOIs to ImageServer polygon-statistics operations.
    """
    geometry = validate_geojson_geometry(geometry)
    if geometry["type"] == "Polygon":
        polygons = [geometry["coordinates"]]
    elif geometry["type"] == "MultiPolygon":
        polygons = geometry["coordinates"]
    else:
        raise ProviderError("ArcGIS polygon conversion requires Polygon or MultiPolygon geometry")

    def signed_area(ring: list[Any]) -> float:
        return 0.5 * sum(
            float(ring[index][0]) * float(ring[index + 1][1])
            - float(ring[index + 1][0]) * float(ring[index][1])
            for index in range(len(ring) - 1)
        )

    def oriented(ring: list[Any], *, clockwise: bool) -> list[list[float]]:
        values = [[float(point[0]), float(point[1])] for point in ring]
        is_clockwise = signed_area(values) < 0
        if is_clockwise != clockwise:
            values = list(reversed(values))
        if values[0] != values[-1]:
            values.append(list(values[0]))
        return values

    rings: list[list[list[float]]] = []
    for polygon in polygons:
        rings.append(oriented(polygon[0], clockwise=True))
        for hole in polygon[1:]:
            rings.append(oriented(hole, clockwise=False))
    return {"rings": rings, "spatialReference": {"wkid": int(wkid)}}



def _point_on_segment(x: float, y: float, a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> bool:
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    cross = (x - ax) * (by - ay) - (y - ay) * (bx - ax)
    scale = max(1.0, abs(ax), abs(ay), abs(bx), abs(by), abs(x), abs(y))
    if abs(cross) > 1e-12 * scale:
        return False
    return min(ax, bx) - 1e-12 <= x <= max(ax, bx) + 1e-12 and min(ay, by) - 1e-12 <= y <= max(ay, by) + 1e-12


def _point_in_ring(x: float, y: float, ring: list[Any]) -> bool:
    inside = False
    for index in range(len(ring) - 1):
        a = ring[index]
        b = ring[index + 1]
        if _point_on_segment(x, y, a, b):
            return True
        ax, ay = float(a[0]), float(a[1])
        bx, by = float(b[0]), float(b[1])
        intersects = ((ay > y) != (by > y)) and (
            x < (bx - ax) * (y - ay) / (by - ay) + ax
        )
        if intersects:
            inside = not inside
    return inside


def point_in_geojson_geometry(x: float, y: float, geometry: dict[str, Any]) -> bool:
    """Return whether a WGS84 point is contained by a supported GeoJSON geometry.

    Polygon holes are excluded. Boundary points on an outer ring are treated as
    contained; points on a hole boundary are treated as excluded. This helper is
    intentionally dependency-free so acquisition providers can perform local
    clipping of point datasets after a broader authoritative service query.
    """
    geometry = validate_geojson_geometry(geometry)
    geometry_type = geometry["type"]
    coordinates = geometry["coordinates"]
    x = float(x)
    y = float(y)
    if not math.isfinite(x) or not math.isfinite(y):
        return False
    if geometry_type == "Point":
        return math.isclose(x, float(coordinates[0]), abs_tol=1e-12) and math.isclose(
            y, float(coordinates[1]), abs_tol=1e-12
        )
    if geometry_type == "Polygon":
        if not _point_in_ring(x, y, coordinates[0]):
            return False
        return not any(_point_in_ring(x, y, hole) for hole in coordinates[1:])
    if geometry_type == "MultiPolygon":
        return any(point_in_geojson_geometry(x, y, {"type": "Polygon", "coordinates": polygon}) for polygon in coordinates)
    return False



def _segments_intersect(a: Any, b: Any, c: Any, d: Any) -> bool:
    """Return whether two 2D closed line segments intersect."""
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    cx, cy = float(c[0]), float(c[1])
    dx, dy = float(d[0]), float(d[1])

    def orient(px: float, py: float, qx: float, qy: float, rx: float, ry: float) -> float:
        return (qx - px) * (ry - py) - (qy - py) * (rx - px)

    o1 = orient(ax, ay, bx, by, cx, cy)
    o2 = orient(ax, ay, bx, by, dx, dy)
    o3 = orient(cx, cy, dx, dy, ax, ay)
    o4 = orient(cx, cy, dx, dy, bx, by)
    eps = 1e-12 * max(1.0, abs(ax), abs(ay), abs(bx), abs(by), abs(cx), abs(cy), abs(dx), abs(dy))
    if ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps)) and (
        (o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps)
    ):
        return True
    if abs(o1) <= eps and _point_on_segment(cx, cy, a, b):
        return True
    if abs(o2) <= eps and _point_on_segment(dx, dy, a, b):
        return True
    if abs(o3) <= eps and _point_on_segment(ax, ay, c, d):
        return True
    if abs(o4) <= eps and _point_on_segment(bx, by, c, d):
        return True
    return False


def _geojson_rings(geometry: dict[str, Any]) -> list[list[Any]]:
    geometry = validate_geojson_geometry(geometry)
    if geometry["type"] == "Polygon":
        return list(geometry["coordinates"])
    if geometry["type"] == "MultiPolygon":
        return [ring for polygon in geometry["coordinates"] for ring in polygon]
    return []


def _point_in_esri_rings(x: float, y: float, rings: list[Any]) -> bool:
    """Use an even/odd fill rule across ArcGIS rings, including holes/multipart polygons."""
    inside = False
    for ring in rings:
        if not isinstance(ring, list) or len(ring) < 4:
            continue
        if any(_point_on_segment(x, y, ring[i], ring[i + 1]) for i in range(len(ring) - 1)):
            return True
        if _point_in_ring(x, y, ring):
            inside = not inside
    return inside


def point_in_esri_feature_geometry(x: float, y: float, feature_geometry: Any) -> bool:
    """Return whether a WGS84 point is contained by an ArcGIS point/polygon geometry.

    ArcGIS polygon rings are evaluated with the same even/odd fill rule used by
    the intersection helper, including multipart polygons and holes. This helper
    is intentionally dependency-free for deterministic post-acquisition screens.
    """
    if not isinstance(feature_geometry, dict):
        return False
    try:
        x = float(x)
        y = float(y)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(x) or not math.isfinite(y):
        return False
    if "x" in feature_geometry and "y" in feature_geometry:
        try:
            return math.isclose(x, float(feature_geometry["x"]), abs_tol=1e-12) and math.isclose(
                y, float(feature_geometry["y"]), abs_tol=1e-12
            )
        except (TypeError, ValueError):
            return False
    rings = feature_geometry.get("rings")
    return _point_in_esri_rings(x, y, rings) if isinstance(rings, list) else False


def esri_feature_intersects_geojson(feature_geometry: Any, aoi_geometry: dict[str, Any]) -> bool:
    """Return whether an ArcGIS point/polygon feature intersects an exact GeoJSON AOI.

    This dependency-free test is intended for locally clipping candidate features
    returned by a broader remote envelope query. It does not compute intersection
    acreage. Polygon holes and multipart ArcGIS rings are handled with an even/odd
    fill rule.
    """
    aoi_geometry = validate_geojson_geometry(aoi_geometry)
    if not isinstance(feature_geometry, dict):
        return False
    if "x" in feature_geometry and "y" in feature_geometry:
        return point_in_geojson_geometry(float(feature_geometry["x"]), float(feature_geometry["y"]), aoi_geometry)
    paths = feature_geometry.get("paths")
    if isinstance(paths, list) and paths:
        aoi_rings = _geojson_rings(aoi_geometry)
        if not aoi_rings:
            return False
        for path in paths:
            if not isinstance(path, list) or not path:
                continue
            for vertex in path:
                if isinstance(vertex, (list, tuple)) and len(vertex) >= 2 and point_in_geojson_geometry(
                    float(vertex[0]), float(vertex[1]), aoi_geometry
                ):
                    return True
            for index in range(len(path) - 1):
                for aoi_ring in aoi_rings:
                    for ring_index in range(len(aoi_ring) - 1):
                        if _segments_intersect(path[index], path[index + 1], aoi_ring[ring_index], aoi_ring[ring_index + 1]):
                            return True
        return False
    rings = feature_geometry.get("rings")
    if not isinstance(rings, list) or not rings:
        return False
    aoi_rings = _geojson_rings(aoi_geometry)
    if not aoi_rings:
        return False

    # Boundary crossings establish intersection regardless of containment.
    for source_ring in rings:
        if not isinstance(source_ring, list) or len(source_ring) < 4:
            continue
        for aoi_ring in aoi_rings:
            for i in range(len(source_ring) - 1):
                for j in range(len(aoi_ring) - 1):
                    if _segments_intersect(source_ring[i], source_ring[i + 1], aoi_ring[j], aoi_ring[j + 1]):
                        return True

    # A source-ring vertex inside the AOI means some source polygon area reaches the AOI.
    for source_ring in rings:
        if isinstance(source_ring, list) and source_ring:
            x, y = float(source_ring[0][0]), float(source_ring[0][1])
            if point_in_geojson_geometry(x, y, aoi_geometry):
                return True

    # Conversely, an AOI outer-ring vertex inside the ArcGIS polygon catches a
    # source polygon that fully contains the AOI. Use only outer AOI rings here.
    polygons = [aoi_geometry["coordinates"]] if aoi_geometry["type"] == "Polygon" else aoi_geometry["coordinates"]
    for polygon in polygons:
        outer = polygon[0]
        if outer:
            x, y = float(outer[0][0]), float(outer[0][1])
            if _point_in_esri_rings(x, y, rings):
                return True
    return False


def geojson_to_wkt(geometry: dict[str, Any]) -> str:
    """Serialize supported GeoJSON geometry to WKT using lon/lat coordinate order."""
    geometry = validate_geojson_geometry(geometry)

    def number(value: Any) -> str:
        numeric = float(value)
        text = f"{numeric:.12f}".rstrip("0").rstrip(".")
        return "0" if text in {"-0", ""} else text

    def point_text(point: Any) -> str:
        return f"{number(point[0])} {number(point[1])}"

    def ring_text(ring: Any) -> str:
        return "(" + ",".join(point_text(point) for point in ring) + ")"

    geometry_type = geometry["type"]
    coordinates = geometry["coordinates"]
    if geometry_type == "Point":
        return f"POINT({point_text(coordinates)})"
    if geometry_type == "Polygon":
        return "POLYGON(" + ",".join(ring_text(ring) for ring in coordinates) + ")"
    if geometry_type == "MultiPolygon":
        polygons = []
        for polygon in coordinates:
            polygons.append("(" + ",".join(ring_text(ring) for ring in polygon) + ")")
        return "MULTIPOLYGON(" + ",".join(polygons) + ")"
    raise ProviderError(f"Unsupported geometry type: {geometry_type}")


def geojson_to_esri_geometry(geometry: dict[str, Any]) -> tuple[dict[str, Any], str]:
    geometry = validate_geojson_geometry(geometry)
    geometry_type = geometry["type"]
    coordinates = geometry["coordinates"]
    if geometry_type == "Point":
        return {"x": coordinates[0], "y": coordinates[1], "spatialReference": {"wkid": 4326}}, "esriGeometryPoint"
    if geometry_type == "Polygon":
        return {"rings": coordinates, "spatialReference": {"wkid": 4326}}, "esriGeometryPolygon"
    if geometry_type == "MultiPolygon":
        rings: list[Any] = []
        for polygon in coordinates:
            rings.extend(polygon)
        return {"rings": rings, "spatialReference": {"wkid": 4326}}, "esriGeometryPolygon"
    raise ProviderError(f"Unsupported geometry type: {geometry_type}")

def esri_geometry_to_geojson(geometry: Any) -> dict[str, Any]:
    if not isinstance(geometry, dict):
        raise ProviderError("ArcGIS feature is missing a geometry mapping")
    if "x" in geometry and "y" in geometry:
        return validate_geojson_geometry({"type": "Point", "coordinates": [geometry["x"], geometry["y"]]})
    rings = geometry.get("rings")
    if isinstance(rings, list) and rings:
        # ArcGIS polygon responses expose rings. Preserve them as a GeoJSON polygon;
        # providers needing multipart/hole reconstruction may normalize further later.
        return validate_geojson_geometry({"type": "Polygon", "coordinates": rings})
    raise ProviderError("Unsupported ArcGIS geometry; expected point x/y or polygon rings")
