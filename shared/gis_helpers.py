"""Small GeoJSON and Esri feature helpers used by collection screening scripts."""
from __future__ import annotations

import math
from typing import Any


def attribute_text(feature: dict[str, Any], *keys: str) -> str:
    attributes = feature.get("attributes") or {}
    if not isinstance(attributes, dict):
        return ""
    for key in keys:
        value = attributes.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def municipality_name(feature: dict[str, Any]) -> str:
    return attribute_text(
        feature,
        "NAME10", "NAMELSAD10", "NAME", "Name", "MUNI_NAME", "Municipality",
        "MUNICIPALITY", "CITY_NAME", "CITYNAME", "PLACE_NAME", "LABEL", "LABELTXT",
        "FULLNAME", "FULL_NAME",
    )


def feature_list(payload: dict[str, Any]) -> list[dict[str, Any]]:
    selection = payload.get("selection")
    if isinstance(selection, dict) and isinstance(selection.get("features"), list):
        return [x for x in selection["features"] if isinstance(x, dict)]
    features = payload.get("features")
    return [x for x in features if isinstance(x, dict)] if isinstance(features, list) else []


def valhalla_features(payload: dict[str, Any]) -> list[dict[str, Any]]:
    response = payload.get("response")
    if not isinstance(response, dict) or response.get("type") != "FeatureCollection":
        raise ValueError("Valhalla acquisition artifact is missing its GeoJSON FeatureCollection response")
    features = response.get("features")
    if not isinstance(features, list):
        raise ValueError("Valhalla FeatureCollection is missing features")
    return [x for x in features if isinstance(x, dict)]


def local_xy_feet(point: tuple[float, float], origin: tuple[float, float]) -> tuple[float, float]:
    lon, lat = point
    lon0, lat0 = origin
    feet_per_degree_lat = 364000.0
    feet_per_degree_lon = feet_per_degree_lat * math.cos(math.radians((lat + lat0) / 2.0))
    return (lon - lon0) * feet_per_degree_lon, (lat - lat0) * feet_per_degree_lat


def point_segment_distance_feet(point: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    px, py = 0.0, 0.0
    ax, ay = local_xy_feet(a, point)
    bx, by = local_xy_feet(b, point)
    dx, dy = bx - ax, by - ay
    if dx == 0.0 and dy == 0.0:
        return math.hypot(ax - px, ay - py)
    t = max(0.0, min(1.0, -((ax * dx) + (ay * dy)) / (dx * dx + dy * dy)))
    qx, qy = ax + t * dx, ay + t * dy
    return math.hypot(qx, qy)
