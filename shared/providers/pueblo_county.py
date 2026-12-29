#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

try:
    from shared.property_discovery import owner_match_basis
except ImportError:  # acquisition_queue.py imports providers with shared/ on sys.path
    from property_discovery import owner_match_basis  # type: ignore

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .html_results import result_table_rows


SEARCH_BASE_URL = "https://puebloco-search.gsacorp.io/search/r"
USER_AGENT = "BookWorks/3.4"


class _ResultTableParser(HTMLParser):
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


def _parse_currency(value: str) -> float | None:
    text = str(value or "").strip().replace("$", "").replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _result_rows(body: bytes, label: str) -> list[dict[str, str]]:
    parser = _ResultTableParser()
    parser.feed(body.decode("utf-8", errors="ignore"))
    required = ["parcel id", "owner name", "site address", "net assessed value"]
    return result_table_rows(
        parser.tables,
        required=required,
        keys=["parcel id", "owner name"],
        html=body.decode("utf-8", errors="ignore"),
        label=label,
    )


class PuebloCountyProvider(AcquisitionProvider):
    """Acquire Pueblo County Assessor parcel-search results by bounded owner name.

    Pueblo County links the GSA-hosted assessor property search as its official
    property-search application. The quick-search route accepts a bounded search
    term and returns parcel results containing Parcel ID, Owner Name, Site Address,
    and Net Assessed Value. BookWorks archives the response before normalization
    and retains only rows whose owner field actually matches the requested owner
    tokens, preventing address/identifier matches from becoming owner candidates.
    """

    name = "pueblo-county"
    version = "1"
    supported_operations = ("search_property_owner",)

    def __init__(self, opener: Callable[..., Any] | None = None) -> None:
        self._opener = opener or urlopen

    @staticmethod
    def _validate_jurisdiction(request: AcquisitionRequest) -> None:
        state = str(request.parameters.get("state") or "CO").strip().upper()
        county = str(request.parameters.get("county") or "Pueblo").strip().casefold()
        if state != "CO" or county not in {"pueblo", "pueblo county"}:
            raise ProviderError("Pueblo County owner discovery requires state=CO and county=Pueblo")

    @staticmethod
    def _required_owner(request: AcquisitionRequest) -> str:
        for name in ("owner_name", "owner", "name"):
            value = request.parameters.get(name)
            if value is not None and str(value).strip():
                return str(value).strip()
        raise ProviderError("Pueblo County owner discovery requires owner_name")

    @staticmethod
    def _artifact_path(request: AcquisitionRequest, body: bytes) -> Path:
        digest = hashlib.sha256(body).hexdigest()
        return request.archive_root / "pueblo-county" / request.job_id / f"assessor-search-{digest[:12]}.html"

    @staticmethod
    def _looks_like_search_response(body: bytes) -> bool:
        sample = body[:300_000].decode("utf-8", errors="ignore").casefold()
        return (
            "pueblo county assessor" in sample
            and ("parcel search results" in sample or "no matches found" in sample)
            and "<html" in sample
        )

    @staticmethod
    def _property_candidates(request: AcquisitionRequest, body: bytes) -> list[dict[str, Any]]:
        search_variant = PuebloCountyProvider._required_owner(request)
        canonical_name = str(request.parameters.get("canonical_owner_name") or search_variant).strip()
        owner_definition_id = str(request.parameters.get("owner_definition_id") or "unspecified-owner-definition").strip()
        owner_id = str(request.parameters.get("owner_id") or "unspecified-owner").strip()
        candidates: list[dict[str, Any]] = []
        for row in _result_rows(body, "Pueblo County property search"):
            observed = row["owner name"]
            basis = owner_match_basis(observed, search_variant)
            if basis is None:
                continue
            parcel = row["parcel id"] or None
            address = " ".join((row["site address"] or "").split()) or None
            candidates.append({
                "title": f"Pueblo County candidate {parcel}",
                "summary": "Pueblo County Assessor owner-search result requiring owner-match review.",
                "source_artifact_index": 0,
                "jurisdiction": {"state": "CO", "county": "Pueblo"},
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
                    "account_number": None,
                    "schedule_number": None,
                    "source_record_identifier": parcel,
                },
                "property": {
                    "property_address": address,
                    "assessor_value": _parse_currency(row["net assessed value"]),
                },
                "classification": {"dryland_farm_status": "unknown", "rental_status": "unknown"},
                "open_questions": ["Confirm owner identity before classification or publication selection."],
                "review_notes": [],
            })
        return candidates

    def search_property_owner(self, request: AcquisitionRequest) -> AcquisitionResult:
        self._validate_jurisdiction(request)
        owner = self._required_owner(request)
        url = f"{SEARCH_BASE_URL}/{quote(owner, safe='')}"
        metadata = {
            "authority": "Pueblo County Assessor",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": "owner_name",
            "query_value": owner,
            "request_url": url,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "terms_note": "Pueblo County official property-search application; public interface behavior may change.",
            "verification_note": "Acquisition archives source results and does not confirm owner identity or publication eligibility.",
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = (Path("pueblo-county") / request.job_id).as_posix()
            return AcquisitionResult(
                "completed",
                f"Would request Pueblo County Assessor property search for owner_name={owner}",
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
            raise ProviderError(f"Pueblo County property search returned HTTP {exc.code}", retryable=retryable) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach Pueblo County property search: {exc}", retryable=True) from exc

        if status >= 400:
            raise ProviderError(f"Pueblo County property search returned HTTP {status}", retryable=status >= 500)
        if not body:
            raise ProviderError("Pueblo County property search returned an empty response", retryable=True)
        if not self._looks_like_search_response(body):
            raise ProviderSchemaError(
                "Pueblo County property-search response did not match the expected assessor results page; "
                "the upstream format or access behavior may have changed"
            )

        target = self._artifact_path(request, body)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if target.read_bytes() != body:
                raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        else:
            target.write_bytes(body)

        candidates = self._property_candidates(request, body)
        metadata.update({
            "response_url": final_url,
            "http_status": status,
            "content_type": content_type or "text/html",
            "response_sha256": hashlib.sha256(body).hexdigest(),
            "response_size_bytes": len(body),
            "archive_versioning": "content-addressed",
            "property_candidate_count": len(candidates),
            "owner_result_parcels": sorted({
                str((item.get("identifiers") or {}).get("parcel_number"))
                for item in candidates
                if (item.get("identifiers") or {}).get("parcel_number")
            }),
        })
        return AcquisitionResult(
            "completed",
            f"Archived Pueblo County Assessor property search for owner_name={owner}",
            artifacts=[target],
            metadata=metadata,
            property_candidates=candidates,
        )
