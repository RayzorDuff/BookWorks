#!/usr/bin/env python3
from __future__ import annotations

import re
from typing import Any

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from .base import AcquisitionRequest, AcquisitionResult, ProviderError

# Official Weld County GIS Hub public parcel dataset. The Hub URL embeds the
# ArcGIS Online service item ID and layer index; the provider resolves the live
# service URL from ArcGIS item metadata rather than pinning a hosting hostname.
WELD_PARCELS_ITEM_ID = "37d03225dab04760b4fd9f5f531d313e"
WELD_PARCELS_LAYER = 0
WELD_PARCELS_HUB_URL = "https://gishub.weldgov.com/datasets/37d03225dab04760b4fd9f5f531d313e_0/about"

# Weld County Current Planning directs the public to the county zoning map for
# parcel zoning. This is the public ArcGIS web-mapping application published as
# "Weld Portal - Zoning Search (prod)". The application can point to a web map
# whose layer hosting URL changes independently, so BookWorks follows the item
# graph and selects the unique zoning layer instead of pinning a server URL.
WELD_ZONING_APP_ITEM_ID = "17ec152e38c248f39eea2a6569b32161"
WELD_ZONING_APP_URL = f"https://www.arcgis.com/home/item.html?id={WELD_ZONING_APP_ITEM_ID}"
# Current public Weld GIS fallbacks. The zoning application may not expose its
# underlying service through the application item graph even though Weld publishes
# the same planning/zoning data separately through its GIS Hub. Keep these as
# ArcGIS item anchors rather than service-host URLs so hosting can still move.
WELD_ZONING_OPEN_DATA_ITEM_ID = "5b323cdaecea4fb587d4c84f8fee6cde"
WELD_ZONING_OPEN_DATA_LAYER = 38
WELD_ZONING_OPEN_DATA_HUB_URL = f"https://gishub.weldgov.com/items/{WELD_ZONING_OPEN_DATA_ITEM_ID}"
WELD_ZONING_PLANNING_VIEW_ITEM_ID = "6eb7fc55dccb49efb0487e04d083958f"
WELD_CURRENT_PLANNING_URL = (
    "https://www.weld.gov/Government/Departments/Planning-and-Development-Services/"
    "Planning-and-Zoning/Current-Planning"
)


class WeldCountyGISProvider(ArcGISFeatureServiceProvider):
    """Acquire Weld County parcel geometry and authoritative zoning screening."""

    name = "weld-gis"
    version = "4"
    supported_operations = (
        "search_parcel",
        "search_zoning",
        "describe_layer",
        "query_geometry",
        "query_bbox",
        "query_point",
        "query_radius",
        "download_features",
    )

    PARCEL_FIELD_CANDIDATES = (
        "parcel", "parcelno", "parcelnum", "parcelnumber", "parcelnbr", "parcelid",
        "parcel_no", "parcel_num", "parcel_number", "parcel_nbr", "parcel_id",
    )
    ZONING_FIELD_TOKENS = ("zoning", "zone", "district", "zonedist", "zonecode")
    ITEM_REFERENCE_KEYS = {
        "itemid", "item_id", "portalitemid", "webmap", "webmapid", "webmap_id",
    }

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    @staticmethod
    def _normalized_field(value: str) -> str:
        return re.sub(r"[^a-z0-9]", "", value.lower())

    def _parcel_field(self, description: dict[str, Any], override: Any = None) -> str:
        fields = description.get("fields")
        if not isinstance(fields, list):
            raise ProviderError("Weld parcel layer metadata is missing fields")
        available = [
            str(field.get("name")) for field in fields
            if isinstance(field, dict) and field.get("name")
        ]
        if override:
            if str(override) not in available:
                raise ProviderError(f"Configured Weld parcel field {override!r} is not present in the layer")
            return str(override)
        candidates = {self._normalized_field(name) for name in self.PARCEL_FIELD_CANDIDATES}
        for name in available:
            if self._normalized_field(name) in candidates:
                return name
        raise ProviderError(
            "Could not identify the parcel-number field in current Weld GIS metadata; "
            "pass parcel_field explicitly after reviewing the layer description"
        )

    def _default_layer(self, request: AcquisitionRequest) -> tuple[str, dict[str, Any]]:
        params = request.parameters
        if params.get("layer_url") or params.get("item_id"):
            return self._layer_url(params, self.client)
        return self.client.resolve_item_layer(WELD_PARCELS_ITEM_ID, WELD_PARCELS_LAYER)

    @classmethod
    def _walk_item_graph_values(cls, value: Any, *, label: str = "") -> tuple[list[tuple[str, str]], list[str]]:
        urls: list[tuple[str, str]] = []
        item_ids: list[str] = []
        if isinstance(value, dict):
            local_label = str(value.get("title") or value.get("name") or value.get("label") or label or "")
            for key, child in value.items():
                key_l = str(key).lower()
                if isinstance(child, str):
                    if child.startswith("https://") and ("/FeatureServer" in child or "/MapServer" in child):
                        urls.append((child.rstrip("/"), local_label))
                    if key_l in cls.ITEM_REFERENCE_KEYS and re.fullmatch(r"[0-9a-fA-F]{32}", child.strip()):
                        item_ids.append(child.strip())
                child_urls, child_ids = cls._walk_item_graph_values(child, label=local_label)
                urls.extend(child_urls)
                item_ids.extend(child_ids)
        elif isinstance(value, list):
            for child in value:
                child_urls, child_ids = cls._walk_item_graph_values(child, label=label)
                urls.extend(child_urls)
                item_ids.extend(child_ids)
        return urls, item_ids

    @staticmethod
    def _zoning_score(name: str) -> int:
        normalized = name.lower()
        score = 0
        if "zoning" in normalized:
            score += 100
        elif "zone" in normalized:
            score += 50
        if "unincorporated" in normalized:
            score += 40
        if "weld" in normalized:
            score += 10
        return score

    def _candidate_layers_from_service(self, service_url: str, label: str) -> list[tuple[int, str, dict[str, Any]]]:
        if re.search(r"/(?:FeatureServer|MapServer)/\d+$", service_url, flags=re.I):
            description = self.client.describe_layer(service_url)
            name = str(description.get("name") or label or service_url)
            return [(self._zoning_score(f"{label} {name}"), service_url, description)]

        description = self.client.describe_layer(service_url)
        layers = description.get("layers")
        candidates: list[tuple[int, str, dict[str, Any]]] = []
        if not isinstance(layers, list):
            return candidates
        for layer in layers:
            if not isinstance(layer, dict) or layer.get("id") is None:
                continue
            name = str(layer.get("name") or "")
            score = self._zoning_score(f"{label} {name}")
            if score <= 0:
                continue
            layer_url = f"{service_url.rstrip('/')}/{int(layer['id'])}"
            layer_description = self.client.describe_layer(layer_url)
            candidates.append((score, layer_url, layer_description))
        return candidates

    def _item_graph_candidates(self, root_item_id: str) -> tuple[list[tuple[int, str, dict[str, Any]]], list[dict[str, Any]]]:
        queue = [root_item_id]
        visited: set[str] = set()
        discovered_urls: list[tuple[str, str]] = []
        provenance_items: list[dict[str, Any]] = []

        while queue and len(visited) < 12:
            item_id = queue.pop(0)
            if item_id in visited:
                continue
            visited.add(item_id)
            item = self.client.get_item(item_id)
            provenance_items.append({
                key: item.get(key) for key in ("id", "title", "type", "owner", "modified", "url")
                if item.get(key) is not None
            })
            item_url = item.get("url")
            if isinstance(item_url, str) and item_url.startswith("https://") and ("/FeatureServer" in item_url or "/MapServer" in item_url):
                discovered_urls.append((item_url.rstrip("/"), str(item.get("title") or "")))
            data = self.client.get_item_data(item_id)
            urls, refs = self._walk_item_graph_values(data, label=str(item.get("title") or ""))
            discovered_urls.extend(urls)
            for ref in refs:
                if ref not in visited and ref not in queue:
                    queue.append(ref)

        unique_urls: dict[str, str] = {}
        for url, label in discovered_urls:
            if url not in unique_urls or len(label) > len(unique_urls[url]):
                unique_urls[url] = label

        candidates: list[tuple[int, str, dict[str, Any]]] = []
        for url, label in unique_urls.items():
            try:
                candidates.extend(self._candidate_layers_from_service(url, label))
            except ProviderError:
                continue
        return [candidate for candidate in candidates if candidate[0] > 0], provenance_items

    def _resolve_zoning_layer(self) -> tuple[str, dict[str, Any]]:
        candidates, provenance_items = self._item_graph_candidates(WELD_ZONING_APP_ITEM_ID)
        discovery_path = "zoning_application_graph"

        # In the current public configuration the Web Mapping Application can be
        # reachable while its item data does not expose the backing query layer.
        # Weld GIS also publishes a dedicated Zoning_open_data layer through its
        # public Hub. Resolve that item dynamically before trying the broader
        # Planning View service.
        if not candidates:
            try:
                layer_url, item = self.client.resolve_item_layer(
                    WELD_ZONING_OPEN_DATA_ITEM_ID, WELD_ZONING_OPEN_DATA_LAYER
                )
                description = self.client.describe_layer(layer_url)
                provenance_items.append({
                    key: item.get(key) for key in ("id", "title", "type", "owner", "modified", "url")
                    if item.get(key) is not None
                })
                if description.get("geometryType") == "esriGeometryPolygon":
                    fields = self._zoning_fields(description)
                    if fields:
                        candidates.append((
                            max(150, self._zoning_score(f"Zoning_open_data {description.get('name') or ''}")),
                            layer_url,
                            description,
                        ))
                        discovery_path = "weld_gis_hub_zoning_open_data"
            except ProviderError:
                pass

        if not candidates:
            fallback_candidates, fallback_items = self._item_graph_candidates(WELD_ZONING_PLANNING_VIEW_ITEM_ID)
            provenance_items.extend(fallback_items)
            candidates.extend(fallback_candidates)
            if fallback_candidates:
                discovery_path = "planning_view_item_graph"

        if not candidates:
            raise ProviderError(
                "Could not resolve a public zoning layer from the current Weld County zoning application, "
                "Zoning_open_data item, or Planning View item; review the current ArcGIS publication graph "
                "before updating the provider"
            )
        candidates.sort(key=lambda item: item[0], reverse=True)
        best_score = candidates[0][0]
        best = [candidate for candidate in candidates if candidate[0] == best_score]
        unique_best = {candidate[1]: candidate for candidate in best}
        if len(unique_best) != 1:
            raise ProviderError(
                "Weld County zoning discovery resolved multiple equally plausible zoning layers; "
                "review upstream layer configuration instead of guessing"
            )
        _, layer_url, description = next(iter(unique_best.values()))
        return layer_url, {
            "root_item_id": WELD_ZONING_APP_ITEM_ID,
            "discovery_path": discovery_path,
            "zoning_open_data_item_id": WELD_ZONING_OPEN_DATA_ITEM_ID,
            "zoning_open_data_layer": WELD_ZONING_OPEN_DATA_LAYER,
            "zoning_open_data_hub_url": WELD_ZONING_OPEN_DATA_HUB_URL,
            "planning_view_item_id": WELD_ZONING_PLANNING_VIEW_ITEM_ID,
            "visited_items": provenance_items,
            "resolved_layer_name": description.get("name"),
            "resolved_geometry_type": description.get("geometryType"),
            "layer_description": description,
        }

    def _zoning_fields(self, description: dict[str, Any]) -> list[str]:
        fields = description.get("fields")
        if not isinstance(fields, list):
            return []
        result: list[str] = []
        for field in fields:
            if not isinstance(field, dict) or not field.get("name"):
                continue
            name = str(field["name"])
            alias = str(field.get("alias") or "")
            normalized = self._normalized_field(f"{name} {alias}")
            if any(token in normalized for token in self.ZONING_FIELD_TOKENS):
                result.append(name)
        return result

    @staticmethod
    def _parcel_locator(parameters: dict[str, Any]) -> tuple[str | None, tuple[float, float] | None]:
        parcel_value = parameters.get("parcel") or parameters.get("parcel_number")
        parcel = str(parcel_value).strip() if parcel_value is not None and str(parcel_value).strip() else None
        raw_point = parameters.get("point")
        point_supplied = raw_point is not None
        if bool(parcel) == bool(point_supplied):
            raise ProviderError("Weld GIS search_parcel requires exactly one of parcel or point")
        if not point_supplied:
            return parcel, None
        if not isinstance(raw_point, (list, tuple)) or len(raw_point) != 2:
            raise ProviderError("Weld GIS parcel point must be [longitude, latitude] in WGS84")
        try:
            point = (float(raw_point[0]), float(raw_point[1]))
        except (TypeError, ValueError) as exc:
            raise ProviderError("Weld GIS parcel point must be [longitude, latitude] in WGS84") from exc
        lon, lat = point
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise ProviderError("Weld GIS parcel point must be [longitude, latitude] in WGS84")
        return None, point

    def search_parcel(self, request: AcquisitionRequest) -> AcquisitionResult:
        parcel, point = self._parcel_locator(request.parameters)
        if point is not None:
            lon, lat = point
            default_aoi = f"aoi-weld-parcel-point-{lat:.6f}-{lon:.6f}".replace(".", "-")
            aoi_id = str(request.parameters.get("output_aoi_id") or default_aoi)
            if request.dry_run:
                metadata = {
                    "authority": "Weld County GIS",
                    "provider": self.name,
                    "provider_version": self.version,
                    "parcel": None,
                    "parcel_locator": "point",
                    "point": [lon, lat],
                    "point_crs": "EPSG:4326",
                    "arcgis_item_id": str(request.parameters.get("item_id") or WELD_PARCELS_ITEM_ID),
                    "layer": int(request.parameters.get("layer", WELD_PARCELS_LAYER)),
                    "hub_dataset_url": WELD_PARCELS_HUB_URL,
                    "planned_output_aoi_id": aoi_id,
                }
                return AcquisitionResult(
                    "completed",
                    f"Would resolve the Weld County tax parcel intersecting WGS84 point {lon:.6f}, {lat:.6f}",
                    metadata=metadata,
                )
            layer_url, item = self._default_layer(request)
            description = self.client.describe_layer(layer_url)
            parcel_field = self._parcel_field(description, request.parameters.get("parcel_field"))
            params = dict(request.parameters)
            params.update({
                "layer_url": layer_url,
                "where": "1=1",
                "out_fields": params.get("out_fields") or "*",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "create_aoi": True,
                "require_single_feature": True,
                "output_aoi_id": aoi_id,
                "aoi_title": params.get("aoi_title") or "Weld County parcel resolved from bounded point",
            })
            delegated = AcquisitionRequest(
                request.job_id, request.provider, request.operation, params,
                request.archive_root, request.dry_run, request.aoi,
            )
            result = self._query(delegated)
            result.metadata.update({
                "authority": "Weld County GIS",
                "hub_dataset_url": WELD_PARCELS_HUB_URL,
                "parcel": None,
                "parcel_field": parcel_field,
                "parcel_locator": "point",
                "point": [lon, lat],
                "point_crs": "EPSG:4326",
                "arcgis_item_id": item.get("id") or WELD_PARCELS_ITEM_ID,
                "terms_note": "Public GIS data; upstream schema and service hosting may change.",
                "verification_note": (
                    "The WGS84 point is a lookup seed only. The returned Weld County parcel polygon, "
                    "not the input point, is the durable spatial evidence after review and normalization."
                ),
            })
            return result

        assert parcel is not None
        if request.dry_run:
            metadata = {
                "authority": "Weld County GIS",
                "provider": self.name,
                "provider_version": self.version,
                "parcel": parcel,
                "parcel_locator": "parcel",
                "arcgis_item_id": str(request.parameters.get("item_id") or WELD_PARCELS_ITEM_ID),
                "layer": int(request.parameters.get("layer", WELD_PARCELS_LAYER)),
                "hub_dataset_url": WELD_PARCELS_HUB_URL,
                "planned_output_aoi_id": request.parameters.get("output_aoi_id")
                    or f"aoi-weld-parcel-{re.sub(r'[^0-9a-z]+', '-', parcel.lower()).strip('-')}",
            }
            return AcquisitionResult(
                "completed",
                f"Would resolve Weld County GIS parcel {parcel} and acquire its geometry",
                metadata=metadata,
            )
        layer_url, item = self._default_layer(request)
        description = self.client.describe_layer(layer_url)
        parcel_field = self._parcel_field(description, request.parameters.get("parcel_field"))
        escaped = parcel.replace("'", "''")
        params = dict(request.parameters)
        params.update({
            "layer_url": layer_url,
            "where": f"{parcel_field}='{escaped}'",
            "out_fields": params.get("out_fields") or "*",
            "create_aoi": True,
            "require_single_feature": True,
            "output_aoi_id": params.get("output_aoi_id") or f"aoi-weld-parcel-{re.sub(r'[^0-9a-z]+', '-', parcel.lower()).strip('-')}",
            "aoi_title": params.get("aoi_title") or f"Weld County parcel {parcel}",
        })
        delegated = AcquisitionRequest(
            request.job_id,
            request.provider,
            request.operation,
            params,
            request.archive_root,
            request.dry_run,
            request.aoi,
        )
        result = self._query(delegated)
        result.metadata.update({
            "authority": "Weld County GIS",
            "hub_dataset_url": WELD_PARCELS_HUB_URL,
            "parcel": parcel,
            "parcel_field": parcel_field,
            "parcel_locator": "parcel",
            "arcgis_item_id": item.get("id") or WELD_PARCELS_ITEM_ID,
            "terms_note": "Public GIS data; upstream schema and service hosting may change.",
            "verification_note": "Acquired geometry remains draft until reviewed and normalized.",
        })
        return result

    def search_zoning(self, request: AcquisitionRequest) -> AcquisitionResult:
        if not request.aoi or not isinstance(request.aoi.get("geometry"), dict):
            raise ProviderError("Weld GIS search_zoning requires a referenced parcel AOI")
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would resolve the current Weld County zoning application and query zoning for {request.aoi.get('id')}",
                metadata={
                    "authority": "Weld County Planning and Development Services / GIS",
                    "provider": self.name,
                    "provider_version": self.version,
                    "operation": request.operation,
                    "zoning_application_item_id": WELD_ZONING_APP_ITEM_ID,
                    "zoning_application_url": WELD_ZONING_APP_URL,
                    "current_planning_url": WELD_CURRENT_PLANNING_URL,
                    "aoi_id": request.aoi.get("id"),
                },
            )

        layer_url, discovery = self._resolve_zoning_layer()
        description = discovery.pop("layer_description")
        geometry_type = str(description.get("geometryType") or "")
        if geometry_type and geometry_type != "esriGeometryPolygon":
            raise ProviderError(f"Resolved Weld zoning layer is not polygon geometry: {geometry_type}")
        zoning_fields = self._zoning_fields(description)
        params = dict(request.parameters)
        params.update({
            "layer_url": layer_url,
            "where": params.get("where") or "1=1",
            "out_fields": params.get("out_fields") or "*",
            "remote_geometry_mode": "bbox",
            "clip_to_aoi": True,
        })
        delegated = AcquisitionRequest(
            request.job_id, request.provider, request.operation, params,
            request.archive_root, request.dry_run, request.aoi,
        )
        result = self._query(delegated)
        result.metadata.update({
            "authority": "Weld County Planning and Development Services / GIS",
            "zoning_application_item_id": WELD_ZONING_APP_ITEM_ID,
            "zoning_application_url": WELD_ZONING_APP_URL,
            "current_planning_url": WELD_CURRENT_PLANNING_URL,
            "zoning_layer_discovery": discovery,
            "zoning_field_candidates": zoning_fields,
            "terms_note": "Public county zoning map data; upstream application, layer hosting, schema, and code may change.",
            "verification_note": "GIS zoning is screening evidence; permitted/conditional uses require review against current Weld County Code and applicable permits.",
        })
        if result.metadata.get("feature_count", 0) == 0:
            result.status = "partial"
            result.message = "Weld County zoning layer returned no polygon intersecting the referenced parcel AOI"
        elif not zoning_fields:
            result.status = "partial"
            result.message = "Weld County zoning polygons were archived but the current schema exposes no recognizable zoning field"
        return result

    def describe_layer(self, request: AcquisitionRequest) -> AcquisitionResult:
        if request.parameters.get("layer_url") or request.parameters.get("item_id"):
            return super().describe_layer(request)
        params = dict(request.parameters)
        params.update({"item_id": WELD_PARCELS_ITEM_ID, "layer": WELD_PARCELS_LAYER})
        delegated = AcquisitionRequest(
            request.job_id, request.provider, request.operation, params,
            request.archive_root, request.dry_run, request.aoi,
        )
        result = super().describe_layer(delegated)
        result.metadata.update({"authority": "Weld County GIS", "hub_dataset_url": WELD_PARCELS_HUB_URL})
        return result
