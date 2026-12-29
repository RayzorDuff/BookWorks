#!/usr/bin/env python3
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError

BASE_URL = "https://www.ncei.noaa.gov/swdiws/csv"
USER_AGENT = "BookWorks/3.3"


class NOAASWDIProvider(AcquisitionProvider):
    """Acquire bounded NOAA/NCEI SWDI summaries for parcel hazard context.

    The first supported workflow uses NEXRAD Level-III hail-signature tile summaries.
    SWDI documents a maximum one-year request interval, so this provider chunks a
    longer requested period into annual calls and archives one consolidated JSON
    result per acquisition job.
    """

    name = "noaa-swdi"
    version = "1"
    supported_operations = ("download_dataset",)

    def __init__(self, opener: Callable[..., Any] | None = None) -> None:
        self._opener = opener or urlopen

    @staticmethod
    def _required_text(params: dict[str, Any], key: str) -> str:
        value = params.get(key)
        if value is None or not str(value).strip():
            raise ProviderError(f"Parameter '{key}' is required")
        return str(value).strip()

    @staticmethod
    def _parse_date(value: str, key: str) -> date:
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ProviderError(f"Parameter '{key}' must be YYYY-MM-DD") from exc

    @staticmethod
    def _center(request: AcquisitionRequest) -> tuple[float, float]:
        if request.aoi is None:
            raise ProviderError("NOAA SWDI tile summary requires an AOI")
        bounds = request.aoi.get("bounds")
        if not isinstance(bounds, list) or len(bounds) != 4:
            raise ProviderError("AOI must contain [min_lon,min_lat,max_lon,max_lat] bounds")
        min_lon, min_lat, max_lon, max_lat = (float(v) for v in bounds)
        lon = (min_lon + max_lon) / 2.0
        lat = (min_lat + max_lat) / 2.0
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise ProviderError("AOI center is outside valid WGS84 coordinates")
        return lon, lat

    @staticmethod
    def _chunks(start: date, end: date) -> list[tuple[date, date]]:
        if end < start:
            raise ProviderError("end_date must be on or after start_date")
        # SWDI end dates are exclusive. The requested end date is inclusive, so
        # use end+1 day and ensure each service call spans no more than one year.
        stop = end + timedelta(days=1)
        rows: list[tuple[date, date]] = []
        cur = start
        while cur < stop:
            try:
                next_year = cur.replace(year=cur.year + 1)
            except ValueError:  # Feb 29
                next_year = cur.replace(year=cur.year + 1, day=28)
            nxt = min(next_year, stop)
            rows.append((cur, nxt))
            cur = nxt
        return rows

    @staticmethod
    def _url(dataset: str, start: date, end_exclusive: date, lon: float, lat: float) -> str:
        period = f"{start:%Y%m%d}:{end_exclusive:%Y%m%d}"
        query = urlencode({"stat": f"tilesum:{lon:.6f},{lat:.6f}"})
        return f"{BASE_URL}/{dataset}/{period}/10000000?{query}"

    def _get(self, url: str) -> bytes:
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/csv,*/*;q=0.8"})
        try:
            with self._opener(request, timeout=90) as response:
                status = int(getattr(response, "status", 200) or 200)
                body = response.read()
        except HTTPError as exc:
            retryable = exc.code in {408, 425, 429} or 500 <= exc.code <= 599
            raise ProviderError(f"NOAA SWDI returned HTTP {exc.code}", retryable=retryable) from exc
        except URLError as exc:
            raise ProviderError(f"Could not reach NOAA SWDI: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(f"NOAA SWDI returned HTTP {status}", retryable=status >= 500 or status == 429)
        lines = body.decode("utf-8", errors="replace").strip().splitlines()
        if not lines or lines[0].lstrip().startswith(("<", "{", "[")) or not ("," in lines[0] or lines[0] == "summary"):
            raise ProviderSchemaError("NOAA SWDI response is not the expected CSV")
        return body

    def download_dataset(self, request: AcquisitionRequest) -> AcquisitionResult:
        params = request.parameters
        dataset = self._required_text(params, "dataset").lower()
        if dataset != "nx3hail":
            raise ProviderError("NOAA SWDI provider currently supports dataset 'nx3hail' only")
        mode = str(params.get("mode") or "tile_summary").strip().lower()
        if mode != "tile_summary":
            raise ProviderError("NOAA SWDI provider currently supports mode 'tile_summary' only")
        start = self._parse_date(self._required_text(params, "start_date"), "start_date")
        end = self._parse_date(self._required_text(params, "end_date"), "end_date")
        lon, lat = self._center(request)
        chunks = self._chunks(start, end)
        urls = [self._url(dataset, a, b, lon, lat) for a, b in chunks]
        metadata = {
            "authority": "NOAA National Centers for Environmental Information",
            "provider": self.name,
            "provider_version": self.version,
            "dataset": dataset,
            "mode": mode,
            "aoi_id": params.get("aoi_id"),
            "tile_center_lon": lon,
            "tile_center_lat": lat,
            "tile_resolution_degrees": 0.1,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "chunk_count": len(chunks),
            "service": "NOAA Severe Weather Data Inventory (SWDI)",
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "limitations": [
                "SWDI hail signatures are radar-derived probable hail conditions, not parcel damage or an insurance claim.",
                "The tile summary is a 0.1-degree regional cell centered near the parcel and is not a parcel-boundary intersection.",
                "SWDI begins in 1995 and NOAA cautions that absence of data does not prove that no severe weather occurred.",
            ],
        }
        if request.dry_run:
            metadata["planned_urls"] = urls
            return AcquisitionResult("completed", f"Would query {len(chunks)} NOAA SWDI hail-summary interval(s)", metadata=metadata)

        payload_chunks = []
        total_bytes = 0
        for (a, b), url in zip(chunks, urls):
            body = self._get(url)
            total_bytes += len(body)
            payload_chunks.append({
                "start_date": a.isoformat(),
                "end_date_exclusive": b.isoformat(),
                "request_url": url,
                "response_sha256": hashlib.sha256(body).hexdigest(),
                "response_size_bytes": len(body),
                "response_csv": body.decode("utf-8", errors="replace"),
            })
        record = {
            "record_type": "noaa_swdi_hail_tile_summary",
            "version": 1,
            "dataset": dataset,
            "aoi_id": params.get("aoi_id"),
            "tile_center": {"longitude": lon, "latitude": lat},
            "tile_resolution_degrees": 0.1,
            "requested_period": {"start_date": start.isoformat(), "end_date": end.isoformat()},
            "source": {
                "authority": "NOAA National Centers for Environmental Information",
                "service": "Severe Weather Data Inventory",
                "product": "NEXRAD Level-III Hail Signatures",
                "base_url": BASE_URL,
            },
            "limitations": metadata["limitations"],
            "chunks": payload_chunks,
        }
        encoded = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        target = request.archive_root / request.provider / request.job_id / f"hail-tile-summary-{digest[:12]}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(encoded)
        metadata.update({"response_size_bytes": total_bytes, "artifact_sha256": digest})
        return AcquisitionResult(
            "completed",
            f"Archived NOAA SWDI hail tile summary for {start.isoformat()} through {end.isoformat()}",
            artifacts=[target],
            metadata=metadata,
        )
