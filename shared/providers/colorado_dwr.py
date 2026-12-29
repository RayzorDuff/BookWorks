#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .spatial import geometry_bounds, geometry_sha256, point_in_geojson_geometry

DWR_BASE = "https://dwr.state.co.us/Rest/GET/api/v2"
WELL_PERMITS_URL = f"{DWR_BASE}/wellpermits/wellpermit"
STRUCTURES_URL = f"{DWR_BASE}/structures"
DWR_REST_HELP = "https://dwr.state.co.us/rest/get/help"
USER_AGENT = "BookWorks/3.3"
ALLOWED_DOCUMENT_HOSTS = {"dwr.state.co.us", "www.dwr.state.co.us", "dnrweblink.state.co.us"}


class DWRRESTClient:
    def __init__(self, opener: Callable[..., Any] | None = None, timeout: int = 30) -> None:
        self._opener = opener or urlopen
        self.timeout = timeout

    @staticmethod
    def _error_detail(exc: HTTPError) -> str | None:
        try:
            body = exc.read()
        except Exception:
            return None
        if not body:
            return None
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            text = body.decode("utf-8", "replace").strip()
            return text[:500] or None
        if isinstance(payload, dict):
            for key in ("Message", "message", "Error", "error", "ExceptionMessage"):
                value = payload.get(key)
                if value:
                    return str(value)[:500]
        return json.dumps(payload, ensure_ascii=False)[:500]

    def get_json(self, url: str, params: dict[str, Any], api_key: str | None = None) -> tuple[list[dict[str, Any]], str]:
        query_params = {k: v for k, v in params.items() if v is not None}
        # jsonforced preserves the documented ResponseData envelope even when a
        # valid query returns zero rows, avoiding a special HTTP 404 parsing path.
        query_params.setdefault("format", "jsonforced")
        query = urlencode(query_params)
        request_url = f"{url}?{query}"
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if api_key:
            headers["ApiKey"] = api_key
        req = Request(request_url, headers=headers)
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
            code = exc.code
            try:
                detail = self._error_detail(exc)
            finally:
                close = getattr(exc, "close", None)
                if close:
                    close()
            suffix = f": {detail}" if detail else ""
            raise ProviderError(
                f"Colorado DWR REST returned HTTP {code}{suffix}",
                retryable=code >= 500 or code in {408, 429},
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach Colorado DWR REST service: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(f"Colorado DWR REST returned HTTP {status}", retryable=status >= 500)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderSchemaError("Colorado DWR REST returned a non-JSON response") from exc

        # Current CDSS REST JSON responses use a paged object with the
        # actual dataset rows under ResultList. Some endpoint-specific help
        # samples still show a bare array, so retain compatibility with both.
        if isinstance(payload, list):
            rows = payload
        elif isinstance(payload, dict):
            for key in ("Message", "message", "Error", "error", "ExceptionMessage"):
                if payload.get(key):
                    raise ProviderError(f"Colorado DWR REST error: {payload[key]}")
            rows = payload.get("ResultList")
            if rows is None and payload.get("ResultCount") == 0:
                rows = []
            if not isinstance(rows, list):
                raise ProviderSchemaError("Colorado DWR REST response is missing a ResultList array")
        else:
            raise ProviderSchemaError("Colorado DWR REST response must be a JSON object or array")

        if not all(isinstance(item, dict) for item in rows):
            raise ProviderSchemaError("Colorado DWR REST records must be JSON objects")
        if not rows and isinstance(payload, dict) and payload.get("ResultCount"):
            raise ProviderSchemaError("Colorado DWR REST reports results but returned none")
        return rows, final_url

    def download(self, url: str) -> tuple[bytes, str, str]:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_DOCUMENT_HOSTS:
            raise ProviderError("DWR linked-document URL must use HTTPS on an approved Colorado DWR host")
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/pdf,application/octet-stream,*/*"})
        try:
            response = self._opener(req, timeout=self.timeout)
            try:
                body = response.read()
                status = getattr(response, "status", 200)
                content_type = response.headers.get("Content-Type", "application/octet-stream") if hasattr(response, "headers") else "application/octet-stream"
                final_url = response.geturl() if hasattr(response, "geturl") else url
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            code = exc.code
            close = getattr(exc, "close", None)
            if close:
                close()
            raise ProviderError(f"Colorado DWR document returned HTTP {code}", retryable=code >= 500 or code in {408, 429}) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not download Colorado DWR document: {exc}", retryable=True) from exc
        if status >= 400 or not body:
            raise ProviderError(f"Colorado DWR document returned unusable HTTP {status}", retryable=status >= 500)
        return body, final_url, content_type


class ColoradoDWRProvider(AcquisitionProvider):
    """Acquire structured Colorado DWR/CDSS well-permit and structure data."""

    name = "colorado-dwr"
    version = "3"
    supported_operations = (
        "search_well_permit",
        "search_wdid",
        "search_identifier",
        "query_geometry",
        "query_bbox",
        "download_dataset",
        "download_document",
    )

    def __init__(self, client: DWRRESTClient | None = None) -> None:
        self.client = client or DWRRESTClient()

    @staticmethod
    def _slug(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "record"

    @staticmethod
    def _archive_json(request: AcquisitionRequest, payload: dict[str, Any], stem: str) -> Path:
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
    def _api_key(parameters: dict[str, Any]) -> str | None:
        value = parameters.get("api_key")
        # API keys are accepted for local/ad-hoc execution, but the queue should
        # not normally persist credentials. Prefer anonymous access or a future
        # local secret facility. The value is never copied to result metadata.
        return str(value) if value else None

    @staticmethod
    def _dataset(parameters: dict[str, Any], default: str = "structures") -> tuple[str, str, str, str]:
        dataset = str(parameters.get("dataset") or default).lower()
        if dataset in {"wellpermit", "wellpermits", "well-permits", "wells"}:
            return "wellpermits", WELL_PERMITS_URL, "latitude", "longitude"
        if dataset in {"structure", "structures", "wdid"}:
            return "structures", STRUCTURES_URL, "latdecdeg", "longdecdeg"
        raise ProviderError("DWR dataset must be wellpermits or structures")

    @staticmethod
    def _haversine_miles(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
        radius_miles = 3958.7613
        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        dphi = math.radians(lat2 - lat1)
        dlambda = math.radians(lon2 - lon1)
        a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
        return radius_miles * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    @classmethod
    def _location_search_filters(cls, bounds: tuple[float, float, float, float], page_size: int) -> tuple[dict[str, Any], dict[str, float]]:
        xmin, ymin, xmax, ymax = bounds
        center_lon = (xmin + xmax) / 2
        center_lat = (ymin + ymax) / 2
        radius = max(
            cls._haversine_miles(center_lon, center_lat, lon, lat)
            for lon, lat in ((xmin, ymin), (xmin, ymax), (xmax, ymin), (xmax, ymax))
        )
        # The DWR Structures generator documents location searches as a center
        # latitude/longitude plus radius and units, with a maximum 150-mile radius.
        # Add a tiny cushion so coordinate rounding never under-covers the AOI.
        radius = radius + 0.001
        if radius > 150:
            raise ProviderError(f"Colorado DWR location search radius {radius:.3f} miles exceeds the documented 150-mile maximum")
        return (
            {
                "latitude": round(center_lat, 8),
                "longitude": round(center_lon, 8),
                "radius": round(radius, 6),
                "units": "miles",
                "pageSize": page_size,
            },
            {"latitude": center_lat, "longitude": center_lon, "radius_miles": radius},
        )

    @staticmethod
    def _record_point(record: dict[str, Any], lat_field: str, lon_field: str) -> tuple[float, float] | None:
        try:
            lat = float(record.get(lat_field))
            lon = float(record.get(lon_field))
        except (TypeError, ValueError):
            return None
        if not math.isfinite(lat) or not math.isfinite(lon):
            return None
        return lon, lat

    def _acquire(
        self,
        request: AcquisitionRequest,
        dataset: str,
        endpoint: str,
        filters: dict[str, Any],
        stem: str,
        *,
        record_selector: Callable[[dict[str, Any]], bool] | None = None,
        selection_note: str | None = None,
    ) -> AcquisitionResult:
        public_filters = {k: v for k, v in filters.items() if k != "apiKey"}
        metadata = {
            "authority": "Colorado Division of Water Resources / CDSS",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "dataset": dataset,
            "endpoint": endpoint,
            "query": public_filters,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "rest_help": DWR_REST_HELP,
            "limits_note": "CDSS REST documents anonymous daily call/row limits and a per-request record limit; queries should be narrowly scoped.",
            "verification_note": "Acquired DWR records preserve authoritative source data but do not establish private ditch-company ownership or contractual allocation.",
        }
        if request.dry_run:
            return AcquisitionResult("completed", f"Would query Colorado DWR {dataset}", metadata=metadata)
        records, final_url = self.client.get_json(endpoint, filters, self._api_key(request.parameters))
        if record_selector is not None and records:
            lat_field, lon_field = ("latitude", "longitude") if dataset == "wellpermits" else ("latdecdeg", "longdecdeg")
            if not any(lat_field in record and lon_field in record for record in records):
                raise ProviderSchemaError(f"Colorado DWR records lack the {lat_field}/{lon_field} fields")
        selected_records = records if record_selector is None else [record for record in records if record_selector(record)]
        payload = {
            "source": {"authority": metadata["authority"], "endpoint": endpoint, "response_url": final_url},
            "query": public_filters,
            "records": records,
        }
        if record_selector is not None:
            payload["selection"] = {
                "method": selection_note or "local point selection",
                "record_count": len(selected_records),
                "records": selected_records,
            }
        artifact = self._archive_json(request, payload, stem)
        metadata.update({
            "record_count": len(selected_records),
            "returned_record_count": len(records),
            "response_url": final_url,
        })
        if selection_note:
            metadata["selection_note"] = selection_note
        aois: list[dict[str, Any]] = []
        create_aois = bool(request.parameters.get("create_aois"))
        if create_aois or (request.operation in {"search_well_permit", "search_wdid"} and len(selected_records) == 1):
            for record in selected_records:
                if dataset == "wellpermits":
                    lat, lon = record.get("latitude"), record.get("longitude")
                    feature_id = record.get("permit") or record.get("receipt")
                    title = f"Colorado DWR well permit {feature_id}" if feature_id else "Colorado DWR well"
                    prefix = "well-permit"
                else:
                    lat, lon = record.get("latdecdeg"), record.get("longdecdeg")
                    feature_id = record.get("wdid")
                    title = f"Colorado DWR structure {feature_id}" if feature_id else "Colorado DWR structure"
                    prefix = "wdid"
                if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                    continue
                if not math.isfinite(float(lat)) or not math.isfinite(float(lon)):
                    continue
                geometry = {"type": "Point", "coordinates": [float(lon), float(lat)]}
                aoi_id = f"aoi-colorado-dwr-{prefix}-{self._slug(str(feature_id or request.job_id))}"
                aois.append({
                    "id": aoi_id,
                    "title": title,
                    "summary": "Point location acquired from Colorado DWR/CDSS public data.",
                    "geometry": geometry,
                    "crs": {"wkid": 4326, "name": "WGS 84"},
                    "source_url": final_url,
                    "source_layer": endpoint,
                    "source_feature_id": str(feature_id) if feature_id is not None else None,
                    "geometry_sha256": geometry_sha256(geometry),
                })
        status = "completed"
        message = f"Archived {len(selected_records)} selected Colorado DWR {dataset} record(s)"
        if record_selector is None:
            message = f"Archived {len(selected_records)} Colorado DWR {dataset} record(s)"
        if request.parameters.get("require_single_record") and len(selected_records) != 1:
            status = "partial"
            message = f"Expected exactly one Colorado DWR {dataset} record but received {len(selected_records)}"
            aois = []
        return AcquisitionResult(status, message, [artifact], metadata, aois=aois)

    def search_well_permit(self, request: AcquisitionRequest) -> AcquisitionResult:
        receipt = request.parameters.get("receipt")
        permit = request.parameters.get("permit")
        if receipt is None or not str(receipt).strip():
            raise ProviderError(
                "Colorado DWR search_well_permit requires receipt; the current CDSS Well Permits REST generator does not expose permit as a filter"
            )
        receipt = str(receipt).strip()
        expected_permit = str(permit).strip() if permit is not None and str(permit).strip() else None
        result = self._acquire(
            request,
            "wellpermits",
            WELL_PERMITS_URL,
            {"receipt": receipt, "pageSize": 1000},
            f"well-permit-receipt-{self._slug(receipt)}",
        )
        result.metadata["receipt"] = receipt
        if expected_permit:
            result.metadata["expected_permit"] = expected_permit
            if result.artifacts:
                try:
                    archived = json.loads(result.artifacts[0].read_text(encoding="utf-8"))
                    records = archived.get("records", [])
                except (OSError, json.JSONDecodeError, AttributeError):
                    records = []
                returned = [str(row.get("permit")) for row in records if row.get("permit") is not None]
                result.metadata["returned_permits"] = returned
                if returned and any(value.casefold() != expected_permit.casefold() for value in returned):
                    result.status = "partial"
                    result.message = f"DWR receipt {receipt} did not resolve exclusively to expected permit {expected_permit}"
                    result.aois = []
        return result

    def search_wdid(self, request: AcquisitionRequest) -> AcquisitionResult:
        wdid = request.parameters.get("wdid")
        if wdid is None or not str(wdid).strip():
            raise ProviderError("Colorado DWR search_wdid requires wdid")
        wdid = str(wdid).strip()
        return self._acquire(
            request,
            "structures",
            STRUCTURES_URL,
            {"wdid": wdid, "pageSize": 1000},
            f"structure-{self._slug(wdid)}",
        )

    def search_identifier(self, request: AcquisitionRequest) -> AcquisitionResult:
        kind = str(request.parameters.get("identifier_type") or "").lower()
        if kind in {"receipt", "well_receipt", "well-receipt"}:
            params = dict(request.parameters)
            params["receipt"] = params.get("identifier") or params.get("receipt")
            return self.search_well_permit(AcquisitionRequest(
                request.job_id, request.provider, "search_well_permit", params,
                request.archive_root, request.dry_run, request.aoi,
            ))
        if kind in {"permit", "well_permit", "well-permit"}:
            params = dict(request.parameters)
            params["permit"] = params.get("identifier") or params.get("permit")
            if not params.get("receipt"):
                raise ProviderError("DWR permit-number identifier lookup also requires receipt")
            return self.search_well_permit(AcquisitionRequest(
                request.job_id, request.provider, "search_well_permit", params,
                request.archive_root, request.dry_run, request.aoi,
            ))
        if kind in {"wdid", "structure"}:
            params = dict(request.parameters)
            params["wdid"] = params.get("identifier") or params.get("wdid")
            return self.search_wdid(AcquisitionRequest(
                request.job_id, request.provider, "search_wdid", params,
                request.archive_root, request.dry_run, request.aoi,
            ))
        raise ProviderError("Colorado DWR search_identifier requires identifier_type: receipt, permit, or wdid")

    def query_bbox(self, request: AcquisitionRequest) -> AcquisitionResult:
        bbox = request.parameters.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            raise ProviderError("Colorado DWR query_bbox requires bbox: [xmin, ymin, xmax, ymax]")
        xmin, ymin, xmax, ymax = [float(value) for value in bbox]
        if xmin > xmax or ymin > ymax:
            raise ProviderError("Colorado DWR bbox minimums must not exceed maximums")
        dataset, endpoint, lat_field, lon_field = self._dataset(request.parameters)
        filters, search = self._location_search_filters(
            (xmin, ymin, xmax, ymax), int(request.parameters.get("page_size", 50000))
        )
        reserved = {"latitude", "longitude", "radius", "units", "pageSize"}
        for key, value in (request.parameters.get("filters") or {}).items():
            if str(key) in reserved:
                raise ProviderError(f"Colorado DWR spatial filter {key!r} is reserved by the location-search adapter")
            filters[str(key)] = value

        def within_bbox(record: dict[str, Any]) -> bool:
            point = self._record_point(record, lat_field, lon_field)
            return bool(point and xmin <= point[0] <= xmax and ymin <= point[1] <= ymax)

        result = self._acquire(
            request,
            dataset,
            endpoint,
            filters,
            f"{dataset}-bbox",
            record_selector=within_bbox,
            selection_note="DWR location-search circle clipped locally to the requested bounding box",
        )
        result.metadata.update({
            "spatial_filter": "DWR latitude/longitude/radius location search with local bounding-box point clipping",
            "search_center": {"longitude": search["longitude"], "latitude": search["latitude"]},
            "search_radius_miles": search["radius_miles"],
        })
        return result

    def query_geometry(self, request: AcquisitionRequest) -> AcquisitionResult:
        if not request.aoi:
            raise ProviderError("Colorado DWR query_geometry requires an aoi_id")
        geometry = request.aoi.get("geometry")
        if not isinstance(geometry, dict):
            raise ProviderError("Referenced AOI is missing geometry")
        bounds = geometry_bounds(geometry)
        if bounds[0] == bounds[2] and bounds[1] == bounds[3]:
            raise ProviderError("Colorado DWR query_geometry requires a non-zero-area AOI; use a radius search for point AOIs")
        dataset, endpoint, lat_field, lon_field = self._dataset(request.parameters)
        filters, search = self._location_search_filters(
            bounds, int(request.parameters.get("page_size", 50000))
        )
        reserved = {"latitude", "longitude", "radius", "units", "pageSize"}
        for key, value in (request.parameters.get("filters") or {}).items():
            if str(key) in reserved:
                raise ProviderError(f"Colorado DWR spatial filter {key!r} is reserved by the location-search adapter")
            filters[str(key)] = value

        def within_aoi(record: dict[str, Any]) -> bool:
            point = self._record_point(record, lat_field, lon_field)
            return bool(point and point_in_geojson_geometry(point[0], point[1], geometry))

        result = self._acquire(
            request,
            dataset,
            endpoint,
            filters,
            f"{dataset}-aoi-{self._slug(str(request.aoi.get('id') or request.job_id))}",
            record_selector=within_aoi,
            selection_note="DWR location-search circle clipped locally to the exact referenced AOI polygon",
        )
        result.metadata.update({
            "spatial_filter": "DWR latitude/longitude/radius location search with local exact-AOI point clipping",
            "aoi_id": request.aoi.get("id"),
            "search_center": {"longitude": search["longitude"], "latitude": search["latitude"]},
            "search_radius_miles": search["radius_miles"],
        })
        return result

    def download_dataset(self, request: AcquisitionRequest) -> AcquisitionResult:
        dataset, endpoint, _, _ = self._dataset(request.parameters)
        filters = dict(request.parameters.get("filters") or {})
        filters["pageSize"] = int(request.parameters.get("page_size", 50000))
        return self._acquire(request, dataset, endpoint, filters, f"{dataset}-dataset")

    def download_document(self, request: AcquisitionRequest) -> AcquisitionResult:
        url = request.parameters.get("url")
        if not isinstance(url, str) or not url.strip():
            raise ProviderError("Colorado DWR download_document requires url")
        metadata = {
            "authority": "Colorado Division of Water Resources / CDSS",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "request_url": url,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        }
        if request.dry_run:
            return AcquisitionResult("completed", "Would download Colorado DWR linked document", metadata=metadata)
        body, final_url, content_type = self.client.download(url)
        digest = hashlib.sha256(body).hexdigest()
        suffix = ".pdf" if "pdf" in content_type.lower() else ".bin"
        target = request.archive_root / request.provider / request.job_id / f"dwr-document-{digest[:12]}{suffix}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != body:
            raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        if not target.exists():
            target.write_bytes(body)
        metadata.update({
            "response_url": final_url,
            "content_type": content_type,
            "response_sha256": digest,
            "response_size_bytes": len(body),
        })
        return AcquisitionResult("completed", "Archived Colorado DWR linked document", [target], metadata)
