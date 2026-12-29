#!/usr/bin/env python3
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient, USER_AGENT
from .base import AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError

# Larimer County publishes its tax-parcel, subdivision, lot, and zoning layers
# through the county ArcGIS Server used by the public Land Information Locator.
# These service/layer anchors are county-operated public endpoints and avoid
# coupling BookWorks to the interactive Geocortex viewer itself.
LARIMER_PARCELS_SERVICE = "https://maps1.larimer.org/arcgis/rest/services/MapServices/Parcels/MapServer"
LARIMER_TAX_PARCELS_LAYER = 3
LARIMER_SUBDIVISIONS_LAYER = 1
LARIMER_PLATTED_LOTS_LAYER = 4
LARIMER_ZONING_SERVICE = "https://maps1.larimer.org/arcgis/rest/services/MapServices/LC_Zoning/MapServer"
LARIMER_ZONING_LAYER = 0

LARIMER_GIS_DATA_URL = "https://www.larimer.gov/it/gis/digital-data"
LARIMER_ASSESSOR_PUBLIC_DATA_URL = "https://www.larimer.gov/assessor/publicdata"
LARIMER_ASSESSOR_ACCOUNT_CSV = "https://storage.googleapis.com/lc-public/asr/assessor-public-account.csv"
LARIMER_ZONING_GUIDANCE_URL = "https://www.larimer.gov/planning/zoning/search"


class LarimerCountyProvider(ArcGISFeatureServiceProvider):
    """Acquire authoritative Larimer County parcel, assessor, and land-use records."""

    name = "larimer-county"
    version = "2"
    supported_operations = (
        "search_parcel",
        "search_identifier",
        "search_zoning",
        "search_subdivision",
        "search_lot",
        "describe_layer",
        "query_geometry",
        "query_bbox",
        "query_point",
        "query_radius",
        "download_features",
    )

    def __init__(
        self,
        client: ArcGISRESTClient | None = None,
        dataset_opener: Callable[..., Any] | None = None,
        timeout: int = 60,
    ) -> None:
        super().__init__(client=client)
        self._dataset_opener = dataset_opener or urlopen
        self.timeout = timeout

    @staticmethod
    def _layer(service: str, layer: int) -> str:
        return f"{service.rstrip('/')}/{int(layer)}"

    @staticmethod
    def _exact_text(value: Any) -> str:
        return " ".join(str(value or "").strip().upper().split())

    def _delegate_arcgis(
        self,
        request: AcquisitionRequest,
        *,
        layer_url: str,
        where: str = "1=1",
        out_fields: str = "*",
        create_aoi: bool = False,
        output_aoi_id: str | None = None,
        aoi_title: str | None = None,
        require_single_feature: bool = False,
        clip_to_aoi: bool = False,
        remote_geometry_mode: str = "exact",
    ) -> AcquisitionResult:
        params = dict(request.parameters)
        params.update({
            "layer_url": layer_url,
            "where": where,
            "out_fields": out_fields,
            "create_aoi": create_aoi,
            "require_single_feature": require_single_feature,
            "clip_to_aoi": clip_to_aoi,
            "remote_geometry_mode": remote_geometry_mode,
        })
        if output_aoi_id:
            params["output_aoi_id"] = output_aoi_id
        if aoi_title:
            params["aoi_title"] = aoi_title
        delegated = AcquisitionRequest(
            job_id=request.job_id,
            provider=request.provider,
            operation=request.operation,
            parameters=params,
            archive_root=request.archive_root,
            dry_run=request.dry_run,
            aoi=request.aoi,
        )
        result = self._query(delegated)
        result.metadata.update({
            "authority": "Larimer County, Colorado",
            "gis_data_url": LARIMER_GIS_DATA_URL,
            "terms_note": (
                "Larimer County publishes GIS datasets as works in progress and as-is; "
                "acquired GIS remains screening/source evidence until reviewed."
            ),
        })
        return result

    @staticmethod
    def _parcel_locator(parameters: dict[str, Any]) -> tuple[str | None, tuple[float, float] | None]:
        parcel_value = parameters.get("parcel") or parameters.get("parcel_number")
        parcel = str(parcel_value).strip() if parcel_value is not None and str(parcel_value).strip() else None
        raw_point = parameters.get("point")
        point_supplied = raw_point is not None
        if bool(parcel) == bool(point_supplied):
            raise ProviderError("Larimer County search_parcel requires exactly one of parcel or point")
        if not point_supplied:
            return parcel, None
        if not isinstance(raw_point, (list, tuple)) or len(raw_point) != 2:
            raise ProviderError("Larimer County parcel point must be [longitude, latitude] in WGS84")
        try:
            point = (float(raw_point[0]), float(raw_point[1]))
        except (TypeError, ValueError) as exc:
            raise ProviderError("Larimer County parcel point must be [longitude, latitude] in WGS84") from exc
        lon, lat = point
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            raise ProviderError("Larimer County parcel point must be [longitude, latitude] in WGS84")
        return None, point

    def search_parcel(self, request: AcquisitionRequest) -> AcquisitionResult:
        parcel, point = self._parcel_locator(request.parameters)
        layer_url = self._layer(LARIMER_PARCELS_SERVICE, LARIMER_TAX_PARCELS_LAYER)
        if point is not None:
            lon, lat = point
            default_aoi = f"aoi-larimer-parcel-point-{lat:.6f}-{lon:.6f}".replace(".", "-")
            aoi_id = str(request.parameters.get("output_aoi_id") or default_aoi)
            if request.dry_run:
                return AcquisitionResult(
                    "completed",
                    f"Would query Larimer County tax parcel intersecting WGS84 point {lon:.6f}, {lat:.6f}",
                    metadata={
                        "authority": "Larimer County GIS",
                        "provider": self.name,
                        "provider_version": self.version,
                        "parcel_locator": "point",
                        "point": [lon, lat],
                        "point_crs": "EPSG:4326",
                        "layer_url": layer_url,
                        "planned_output_aoi_id": aoi_id,
                        "gis_data_url": LARIMER_GIS_DATA_URL,
                    },
                )
            params = dict(request.parameters)
            params["geometry"] = {"type": "Point", "coordinates": [lon, lat]}
            delegated = AcquisitionRequest(
                job_id=request.job_id,
                provider=request.provider,
                operation=request.operation,
                parameters=params,
                archive_root=request.archive_root,
                dry_run=request.dry_run,
                aoi=request.aoi,
            )
            result = self._delegate_arcgis(
                delegated,
                layer_url=layer_url,
                where="1=1",
                create_aoi=True,
                output_aoi_id=aoi_id,
                aoi_title=str(request.parameters.get("aoi_title") or "Larimer County parcel resolved from bounded point"),
                require_single_feature=True,
            )
            result.metadata.update({
                "parcel": None,
                "parcel_field": "PARCELNUM",
                "parcel_locator": "point",
                "point": [lon, lat],
                "point_crs": "EPSG:4326",
                "verification_note": (
                    "The WGS84 point is a lookup seed only. The returned Larimer County tax-parcel polygon, "
                    "not the input point, is the durable spatial evidence after review and normalization."
                ),
            })
            return result

        assert parcel is not None
        aoi_id = str(request.parameters.get("output_aoi_id") or f"aoi-larimer-parcel-{parcel.lower()}")
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would query Larimer County tax parcel {parcel}",
                metadata={
                    "authority": "Larimer County GIS",
                    "provider": self.name,
                    "provider_version": self.version,
                    "parcel": parcel,
                    "parcel_locator": "parcel",
                    "layer_url": layer_url,
                    "planned_output_aoi_id": aoi_id,
                    "gis_data_url": LARIMER_GIS_DATA_URL,
                },
            )
        escaped = parcel.replace("'", "''")
        result = self._delegate_arcgis(
            request,
            layer_url=layer_url,
            where=f"PARCELNUM='{escaped}'",
            create_aoi=True,
            output_aoi_id=aoi_id,
            aoi_title=str(request.parameters.get("aoi_title") or f"Larimer County parcel {parcel}"),
            require_single_feature=True,
        )
        result.metadata.update({
            "parcel": parcel,
            "parcel_field": "PARCELNUM",
            "parcel_locator": "parcel",
            "verification_note": "Parcel geometry remains draft until reviewed and normalized.",
        })
        return result

    def _spatial_context(self, request: AcquisitionRequest, *, layer_url: str, label: str) -> AcquisitionResult:
        if request.aoi is None or not isinstance(request.aoi.get("geometry"), dict):
            raise ProviderError(f"Larimer County {request.operation} requires an aoi_id")
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would query Larimer County {label} intersecting {request.aoi.get('id')}",
                metadata={
                    "authority": "Larimer County GIS",
                    "provider": self.name,
                    "provider_version": self.version,
                    "aoi_id": request.aoi.get("id"),
                    "layer_url": layer_url,
                    "gis_data_url": LARIMER_GIS_DATA_URL,
                },
            )
        result = self._delegate_arcgis(
            request,
            layer_url=layer_url,
            clip_to_aoi=True,
            remote_geometry_mode="bbox",
        )
        result.metadata["context_type"] = label
        return result

    def search_zoning(self, request: AcquisitionRequest) -> AcquisitionResult:
        result = self._spatial_context(
            request,
            layer_url=self._layer(LARIMER_ZONING_SERVICE, LARIMER_ZONING_LAYER),
            label="zoning",
        )
        result.metadata.update({
            "zoning_guidance_url": LARIMER_ZONING_GUIDANCE_URL,
            "zoning_fields": ["ZONING_DISTRICT", "ZONING_ABBRV_DISTRICT", "ZONING_FILENUM"],
            "verification_note": (
                "Zoning GIS identifies the mapped district; allowed uses, setbacks, and project-specific "
                "requirements require reconciliation against current Larimer County planning guidance and code."
            ),
        })
        if not request.dry_run and result.metadata.get("feature_count") == 0:
            result.status = "partial"
            result.message = "No Larimer County zoning polygon intersected the referenced AOI"
        return result

    def search_subdivision(self, request: AcquisitionRequest) -> AcquisitionResult:
        result = self._spatial_context(
            request,
            layer_url=self._layer(LARIMER_PARCELS_SERVICE, LARIMER_SUBDIVISIONS_LAYER),
            label="subdivision",
        )
        result.metadata["subdivision_fields"] = ["SUBNUM", "SUBNAME", "SUBMJRNAME", "RECEPTNUM", "MUNICIPALITY"]
        if not request.dry_run and result.metadata.get("feature_count") == 0:
            result.status = "partial"
            result.message = "No Larimer County subdivision polygon intersected the referenced AOI"
        return result

    def search_lot(self, request: AcquisitionRequest) -> AcquisitionResult:
        result = self._spatial_context(
            request,
            layer_url=self._layer(LARIMER_PARCELS_SERVICE, LARIMER_PLATTED_LOTS_LAYER),
            label="platted lot",
        )
        result.metadata["lot_fields"] = ["LABEL", "SUBNUM", "SUBNAME"]
        if not request.dry_run and result.metadata.get("feature_count") == 0:
            result.status = "partial"
            result.message = "No Larimer County platted-lot polygon intersected the referenced AOI"
        return result

    def _fetch_account_rows(self, *, field: str, value: str) -> tuple[list[dict[str, str]], dict[str, Any]]:
        req = Request(
            LARIMER_ASSESSOR_ACCOUNT_CSV,
            headers={"User-Agent": USER_AGENT, "Accept": "text/csv,application/octet-stream;q=0.9,*/*;q=0.1"},
        )
        try:
            response = self._dataset_opener(req, timeout=self.timeout)
            try:
                body = response.read()
                status = getattr(response, "status", 200)
                final_url = response.geturl() if hasattr(response, "geturl") else LARIMER_ASSESSOR_ACCOUNT_CSV
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            raise ProviderError(
                f"Larimer County assessor dataset returned HTTP {exc.code}",
                retryable=exc.code >= 500 or exc.code in {408, 429},
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach Larimer County assessor dataset: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(f"Larimer County assessor dataset returned HTTP {status}", retryable=status >= 500)
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ProviderError("Larimer County assessor dataset was not valid UTF-8 CSV") from exc
        reader = csv.DictReader(io.StringIO(text))
        required = {"PARCELNO", "ACCOUNTNO", "SITUSADDRESS", "SHORTLEGALDESCRIPTION", "LANDGROSSACRES", "RUNDATE"}
        if reader.fieldnames is None or not required.issubset(set(reader.fieldnames)):
            missing = sorted(required - set(reader.fieldnames or []))
            raise ProviderSchemaError(
                "Larimer County assessor Account dataset schema changed; missing fields: " + ", ".join(missing)
            )
        target = self._exact_text(value)
        matches: list[dict[str, str]] = []
        keyed_rows = 0
        for row in reader:
            keyed_rows += bool(self._exact_text(row.get(field)))
            candidate = self._exact_text(row.get(field))
            if candidate == target:
                matches.append({key: str(val or "") for key, val in row.items()})
        if not keyed_rows:
            raise ProviderSchemaError(f"Larimer County assessor Account dataset has no rows with a {field}")
        return matches, {
            "url": final_url,
            "sha256": hashlib.sha256(body).hexdigest(),
            "size_bytes": len(body),
            "field_names": list(reader.fieldnames),
        }

    def search_identifier(self, request: AcquisitionRequest) -> AcquisitionResult:
        parcel = request.parameters.get("parcel") or request.parameters.get("parcel_number")
        account = request.parameters.get("account") or request.parameters.get("account_number")
        address = request.parameters.get("address")
        supplied = [("PARCELNO", parcel), ("ACCOUNTNO", account), ("SITUSADDRESS", address)]
        supplied = [(field, str(value).strip()) for field, value in supplied if value is not None and str(value).strip()]
        if len(supplied) != 1:
            raise ProviderError("Larimer County search_identifier requires exactly one of parcel, account, or address")
        field, value = supplied[0]
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would search Larimer County assessor Account dataset for {field}={value}",
                metadata={
                    "authority": "Larimer County Assessor",
                    "provider": self.name,
                    "provider_version": self.version,
                    "dataset_url": LARIMER_ASSESSOR_ACCOUNT_CSV,
                    "public_data_center_url": LARIMER_ASSESSOR_PUBLIC_DATA_URL,
                    "match_field": field,
                    "match_value": value,
                },
            )
        rows, dataset = self._fetch_account_rows(field=field, value=value)
        retrieved_at = datetime.now(timezone.utc).isoformat()
        payload = {
            "authority": "Larimer County Assessor",
            "public_data_center_url": LARIMER_ASSESSOR_PUBLIC_DATA_URL,
            "dataset": {
                **dataset,
                "retrieved_at": retrieved_at,
                "match_field": field,
                "match_value": value,
                "archive_scope": "matching Account dataset row(s); full upstream dataset identified by SHA-256 and byte size",
            },
            "records": rows,
        }
        artifact = self._archive(request, payload, "assessor-account")
        metadata = {
            "authority": "Larimer County Assessor",
            "provider": self.name,
            "provider_version": self.version,
            "dataset_url": dataset["url"],
            "dataset_sha256": dataset["sha256"],
            "dataset_size_bytes": dataset["size_bytes"],
            "public_data_center_url": LARIMER_ASSESSOR_PUBLIC_DATA_URL,
            "match_field": field,
            "match_value": value,
            "match_count": len(rows),
            "retrieved_at": retrieved_at,
            "run_dates": sorted({row.get("RUNDATE") for row in rows if row.get("RUNDATE")}),
            "verification_note": "Assessor dataset rows remain acquisition evidence until reviewed and normalized.",
        }
        if len(rows) != 1:
            return AcquisitionResult(
                "partial",
                f"Expected exactly one Larimer County assessor Account row but received {len(rows)}",
                [artifact],
                metadata,
            )
        return AcquisitionResult(
            "completed",
            f"Archived Larimer County assessor Account row for {field}={value}",
            [artifact],
            metadata,
        )
