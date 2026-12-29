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

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError
from .spatial import bbox_geojson, geojson_to_wkt, geometry_bounds, validate_geojson_geometry

SDA_POST_REST = "https://SDMDataAccess.sc.egov.usda.gov/Tabular/post.rest"
SDA_HELP = "https://sdmdataaccess.nrcs.usda.gov/webservicehelp.aspx"
SDA_ADVANCED = "https://sdmdataaccess.nrcs.usda.gov/documents/AdvancedQueries.html"
USER_AGENT = "BookWorks/3.3"


class SoilDataAccessClient:
    def __init__(self, opener: Callable[..., Any] | None = None, timeout: int = 60) -> None:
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
        text = body.decode("utf-8", "replace").strip()
        return text[:500] or None

    def query(self, sql: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        body = urlencode({
            "SERVICE": "query",
            "REQUEST": "query",
            "QUERY": sql,
            "FORMAT": "JSON+COLUMNNAME",
        }).encode("utf-8")
        req = Request(
            SDA_POST_REST,
            data=body,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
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
            code = exc.code
            try:
                detail = self._error_detail(exc)
            finally:
                close = getattr(exc, "close", None)
                if close:
                    close()
            suffix = f": {detail}" if detail else ""
            raise ProviderError(
                f"USDA Soil Data Access returned HTTP {code}{suffix}",
                retryable=code >= 500 or code in {408, 429},
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach USDA Soil Data Access: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(f"USDA Soil Data Access returned HTTP {status}", retryable=status >= 500)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("USDA Soil Data Access returned a non-JSON response") from exc
        if not isinstance(payload, dict):
            raise ProviderError("USDA Soil Data Access response must be a JSON object")
        for key in ("Error", "error", "Message", "message"):
            if payload.get(key):
                raise ProviderError(f"USDA Soil Data Access error: {payload[key]}")
        table = payload.get("Table")
        if table is None:
            # A single SELECT normally returns Table. Keep the error explicit so an
            # upstream response-shape change fails closed rather than becoming facts.
            raise ProviderError("USDA Soil Data Access response is missing Table")
        records = self._table_records(table)
        return payload, records

    @staticmethod
    def _table_records(table: Any) -> list[dict[str, Any]]:
        if not isinstance(table, list):
            raise ProviderError("USDA Soil Data Access Table must be an array")
        if not table:
            return []
        if all(isinstance(row, dict) for row in table):
            return [dict(row) for row in table]
        header = table[0]
        if not isinstance(header, list) or not header or not all(isinstance(value, str) for value in header):
            raise ProviderError("USDA Soil Data Access Table is missing a column-name row")
        records: list[dict[str, Any]] = []
        for row in table[1:]:
            if not isinstance(row, list):
                raise ProviderError("USDA Soil Data Access Table contains a malformed row")
            if len(row) != len(header):
                raise ProviderError("USDA Soil Data Access Table row width does not match its columns")
            records.append(dict(zip(header, row)))
        return records


class USDASSURGOProvider(AcquisitionProvider):
    """Acquire SSURGO map units intersecting a BookWorks AOI."""

    name = "usda-ssurgo"
    version = "1"
    supported_operations = ("query_geometry", "query_bbox")

    def __init__(self, client: SoilDataAccessClient | None = None) -> None:
        self.client = client or SoilDataAccessClient()

    @staticmethod
    def _sql(wkt: str) -> str:
        # WKT is generated only from validated numeric GeoJSON; doubling quotes is
        # retained as a defensive SQL-string measure.
        escaped = wkt.replace("'", "''")
        return (
            "SELECT S.mukey, M.musym, M.muname, M.nationalmusym, M.farmlndcl, "
            "L.areasymbol, L.areaname "
            "FROM SDA_Get_Mukey_from_intersection_with_WktWgs84('" + escaped + "') AS S "
            "JOIN mapunit AS M ON M.mukey = S.mukey "
            "JOIN legend AS L ON L.lkey = M.lkey "
            "ORDER BY S.mukey"
        )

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
        geometry = request.parameters.get("geometry")
        if isinstance(geometry, dict):
            return validate_geojson_geometry(geometry), None
        raise ProviderError("USDA SSURGO query_geometry requires a referenced AOI or geometry")

    @staticmethod
    def _archive(request: AcquisitionRequest, payload: dict[str, Any], aoi_label: str) -> Path:
        body = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
        digest = hashlib.sha256(body).hexdigest()
        stem = "ssurgo-mapunits" + (f"-{aoi_label}" if aoi_label else "")
        target = request.archive_root / request.provider / request.job_id / f"{stem}-{digest[:12]}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_bytes() != body:
            raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        if not target.exists():
            target.write_bytes(body)
        return target

    def _query(self, request: AcquisitionRequest) -> AcquisitionResult:
        geometry, aoi_id = self._geometry(request)
        wkt = geojson_to_wkt(geometry)
        sql = self._sql(wkt)
        metadata = {
            "authority": "USDA Natural Resources Conservation Service (NRCS)",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "service_url": SDA_POST_REST,
            "service_help": SDA_HELP,
            "advanced_query_documentation": SDA_ADVANCED,
            "aoi_id": aoi_id,
            "bounds": list(geometry_bounds(geometry)),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": (
                "SSURGO identifies mapped soil survey units intersecting the AOI. Soil properties are survey-scale "
                "information and do not substitute for site-specific geotechnical or agronomic investigation."
            ),
        }
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would query USDA SSURGO map units{f' for {aoi_id}' if aoi_id else ''}",
                metadata=metadata,
            )
        response_payload, records = self.client.query(sql)
        archive_payload = {
            "query": {
                "aoi_id": aoi_id,
                "bounds": list(geometry_bounds(geometry)),
                "wkt": wkt,
                "sql": sql,
            },
            "response": response_payload,
            "records": records,
            "source": {
                "authority": "USDA Natural Resources Conservation Service (NRCS)",
                "service": SDA_POST_REST,
            },
        }
        artifact = self._archive(request, archive_payload, aoi_id or "bbox")
        metadata.update({
            "record_count": len(records),
            "mukeys": sorted({str(row.get("mukey")) for row in records if row.get("mukey") is not None}),
            "areasymbols": sorted({str(row.get("areasymbol")) for row in records if row.get("areasymbol") is not None}),
        })
        return AcquisitionResult(
            "completed",
            f"Archived {len(records)} USDA SSURGO map unit record(s)",
            [artifact],
            metadata,
        )

    query_geometry = _query
    query_bbox = _query
