#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:
    from shared.property_discovery import normalize_owner_name
except ImportError:  # acquisition_queue.py imports providers with shared/ on sys.path
    from property_discovery import normalize_owner_name  # type: ignore

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .html_results import result_table_rows


PORTAL_URL = "https://apps.weld.gov/propertyportal/"
USER_AGENT = "BookWorks/3.2"


class _PortalTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell_parts = []

    def handle_data(self, data: str) -> None:
        if self._cell_parts is not None:
            self._cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"td", "th"} and self._cell_parts is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell_parts).split()))
            self._cell_parts = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            if any(self._row):
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            if self._table:
                self.tables.append(self._table)
            self._table = None




def _normalize_owner_result_location(value: str) -> str | None:
    """Return a usable situs/location string or None for county-only placeholders."""
    text = " ".join(str(value or "").split()).strip(" ,")
    if not text:
        return None
    if text.casefold() in {"weld", "weld county"}:
        return None
    return text

def _portal_owner_rows(body: bytes) -> list[dict[str, str]]:
    parser = _PortalTableParser()
    parser.feed(body.decode("utf-8", errors="ignore"))
    required = ["account", "parcel", "owner", "location", "subdivision"]
    return result_table_rows(
        parser.tables,
        required=required,
        keys=["account", "parcel", "owner"],
        html=body.decode("utf-8", errors="ignore"),
        label="Weld County Property Portal",
    )


class WeldCountyProvider(AcquisitionProvider):
    """Acquire authoritative Weld County Property Portal responses.

    The county portal accepts account number, owner name, address, subdivision,
    parcel number, section-township-range, and API number through one search
    input. BookWorks archives the unmodified response before any extraction.
    """

    name = "weld-county"
    version = "1"
    supported_operations = (
        "search_owner",
        "search_property_owner",
        "search_parcel",
        "search_identifier",
        "download_report",
        "extract_acquisition_metadata",
    )

    def __init__(self, opener: Callable[..., Any] | None = None) -> None:
        self._opener = opener or urlopen

    @staticmethod
    def _required(parameters: dict[str, Any], *names: str) -> tuple[str, str]:
        for name in names:
            value = parameters.get(name)
            if value is not None and str(value).strip():
                return name, str(value).strip()
        raise ProviderError(f"One of these parameters is required: {', '.join(names)}")

    def _search_term(self, request: AcquisitionRequest) -> tuple[str, str]:
        if request.operation in {"search_owner", "search_property_owner"}:
            return self._required(request.parameters, "owner_name", "owner", "name")
        if request.operation == "search_parcel":
            return self._required(request.parameters, "parcel", "parcel_number")
        if request.operation == "download_report":
            return self._required(request.parameters, "account", "parcel", "identifier")
        return self._required(request.parameters, "identifier", "account", "parcel", "address")

    @staticmethod
    def _artifact_path(request: AcquisitionRequest, body: bytes) -> Path:
        digest = hashlib.sha256(body).hexdigest()
        return request.archive_root / "weld-county" / request.job_id / f"property-portal-{digest[:12]}.html"

    @staticmethod
    def _looks_like_portal_response(body: bytes) -> bool:
        sample = body[:250_000].decode("utf-8", errors="ignore").lower()
        return (
            "weld county" in sample
            and ("property portal" in sample or "property search" in sample)
            and "<html" in sample
        )

    @staticmethod
    def _validate_property_owner_jurisdiction(request: AcquisitionRequest) -> None:
        state = str(request.parameters.get("state") or "CO").strip().upper()
        county = str(request.parameters.get("county") or "Weld").strip().casefold()
        if state != "CO" or county not in {"weld", "weld county"}:
            raise ProviderError("Weld County owner discovery requires state=CO and county=Weld")

    @staticmethod
    def _property_candidates(request: AcquisitionRequest, body: bytes) -> list[dict[str, Any]]:
        rows = _portal_owner_rows(body)
        search_variant = str(request.parameters.get("owner_name") or request.parameters.get("owner") or request.parameters.get("name") or "").strip()
        canonical_name = str(request.parameters.get("canonical_owner_name") or search_variant).strip()
        owner_definition_id = str(request.parameters.get("owner_definition_id") or "unspecified-owner-definition").strip()
        owner_id = str(request.parameters.get("owner_id") or "unspecified-owner").strip()
        normalized_search = normalize_owner_name(search_variant)
        candidates: list[dict[str, Any]] = []
        for row in rows:
            observed = row["owner"]
            if observed.casefold() == search_variant.casefold():
                basis = "exact_variant"
            elif normalize_owner_name(observed) == normalized_search:
                basis = "normalized_variant"
            else:
                basis = "manual_review"
            account = row["account"] or None
            parcel = row["parcel"] or None
            candidates.append({
                "title": f"Weld County candidate {parcel or account}",
                "summary": "Weld County Assessor owner-search result requiring owner-match review.",
                "source_artifact_index": 0,
                "jurisdiction": {"state": "CO", "county": "Weld"},
                "ownership": {
                    "observed_names": [observed],
                    "matches": [{
                        "owner_definition_id": owner_definition_id,
                        "owner_id": owner_id,
                        "canonical_name": canonical_name,
                        "search_variant": search_variant,
                        "match_basis": basis,
                    }],
                },
                "identifiers": {
                    "parcel_number": parcel,
                    "account_number": account,
                    "schedule_number": None,
                    "source_record_identifier": account or parcel,
                },
                "property": {"property_address": _normalize_owner_result_location(row["location"])},
                "classification": {"dryland_farm_status": "unknown", "rental_status": "unknown"},
                "open_questions": ["Confirm owner identity before classification or publication selection."],
                "review_notes": ([f"County search result listed subdivision: {row['subdivision']}"] if row["subdivision"] else []),
            })
        return candidates

    def _acquire(self, request: AcquisitionRequest) -> AcquisitionResult:
        if request.operation == "search_property_owner":
            self._validate_property_owner_jurisdiction(request)
        query_type, value = self._search_term(request)
        url = f"{PORTAL_URL}?{urlencode({'searchInput': value})}"
        metadata = {
            "authority": "Weld County Assessor",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": query_type,
            "query_value": value,
            "request_url": url,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "terms_note": "Public property information; county portal behavior and content may change.",
            "verification_note": "Acquisition archives a source response and does not verify extracted property facts.",
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = (
                Path("weld-county") / request.job_id
            ).as_posix()
            return AcquisitionResult(
                "completed",
                f"Would request Weld County Property Portal for {query_type}={value}",
                metadata=metadata,
            )

        http_request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"})
        try:
            response = self._opener(http_request, timeout=30)
            try:
                body = response.read()
                status = getattr(response, "status", 200)
                headers = getattr(response, "headers", {})
                content_type = headers.get("Content-Type", "") if hasattr(headers, "get") else ""
                final_url = response.geturl() if hasattr(response, "geturl") else url
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            retryable = exc.code >= 500 or exc.code in {408, 429}
            raise ProviderError(f"Weld County portal returned HTTP {exc.code}", retryable=retryable) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach Weld County portal: {exc}", retryable=True) from exc

        if status >= 400:
            raise ProviderError(f"Weld County portal returned HTTP {status}", retryable=status >= 500)
        if not body:
            raise ProviderError("Weld County portal returned an empty response", retryable=True)
        if not self._looks_like_portal_response(body):
            raise ProviderSchemaError(
                "Weld County portal response did not match the expected property-search page; "
                "the upstream format or access behavior may have changed"
            )

        target = self._artifact_path(request, body)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if target.read_bytes() != body:
                raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        else:
            target.write_bytes(body)

        metadata.update(
            {
                "response_url": final_url,
                "http_status": status,
                "content_type": content_type or "text/html",
                "response_sha256": hashlib.sha256(body).hexdigest(),
                "response_size_bytes": len(body),
                "archive_versioning": "content-addressed",
            }
        )
        property_candidates = self._property_candidates(request, body) if request.operation == "search_property_owner" else []
        if request.operation == "search_property_owner":
            metadata["property_candidate_count"] = len(property_candidates)
            metadata["owner_result_accounts"] = sorted({str((item.get("identifiers") or {}).get("account_number")) for item in property_candidates if (item.get("identifiers") or {}).get("account_number")})
        return AcquisitionResult(
            "completed",
            f"Archived Weld County Property Portal response for {query_type}={value}",
            artifacts=[target],
            metadata=metadata,
            property_candidates=property_candidates,
        )

    search_owner = _acquire
    search_property_owner = _acquire
    search_parcel = _acquire
    search_identifier = _acquire
    download_report = _acquire
    extract_acquisition_metadata = _acquire
