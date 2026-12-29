#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
from html.parser import HTMLParser
import re
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

try:
    from shared.property_discovery import owner_match_basis
except ImportError:  # acquisition_queue.py imports providers with shared/ on sys.path
    from property_discovery import owner_match_basis  # type: ignore

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .pueblo_county import _parse_currency, _result_rows


SEARCH_BASE_URL = "https://loganco-search.gsacorp.io/search/r"
PARCEL_BASE_URL = "https://loganco-search.gsacorp.io/parcel"
USER_AGENT = "BookWorks/3.4"


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if text:
            self.parts.append(text)

    def collapsed(self) -> str:
        return " ".join(self.parts)


def _page_text(body: bytes) -> str:
    parser = _TextParser()
    parser.feed(body.decode("utf-8", errors="ignore"))
    return parser.collapsed()


def _extract_between(text: str, start: str, end: str) -> str | None:
    match = re.search(re.escape(start) + r"\s+(.+?)\s+" + re.escape(end), text, flags=re.IGNORECASE)
    return " ".join(match.group(1).split()) if match else None


def _parse_acreage(text: str) -> float | None:
    match = re.search(r"\bAcreage\s+([0-9][0-9,]*(?:\.[0-9]+)?)\s+Section\b", text, flags=re.IGNORECASE)
    return float(match.group(1).replace(",", "")) if match else None


def _classification_from_detail(text: str) -> tuple[str, list[str]]:
    upper = text.upper()
    has_dryfarm = "DRYFARM LAND" in upper
    has_grazing = "GRAZING LAND" in upper
    has_irrigated = "IRRIGATED" in upper or "IRR LAND" in upper
    notes: list[str] = []
    if has_dryfarm:
        notes.append("Logan County Assessor land lines include DRYFARM LAND.")
    if has_grazing:
        notes.append("Logan County Assessor land lines include GRAZING LAND.")
    if has_irrigated:
        notes.append("Logan County Assessor detail text includes an irrigated-land indicator.")
    if has_dryfarm and has_irrigated:
        return "mixed", notes
    if has_dryfarm and has_grazing:
        return "mixed", notes
    if has_dryfarm:
        return "dryland", notes
    if has_grazing:
        return "pasture-rangeland", notes
    return "unknown", notes


class LoganCountyProvider(AcquisitionProvider):
    """Discover current Logan County parcels by bounded owner name.

    Logan County links the GSA-hosted Assessor Public Records Search from the
    county Assessor page. The site uses the same quick-search/result-table shape
    already exercised by BookWorks for Pueblo County. BookWorks still validates
    the returned page and owner field before creating candidates so an upstream
    format/access change fails closed.
    """

    name = "logan-county"
    version = "1"
    supported_operations = ("search_property_owner", "search_parcel")

    def __init__(self, opener: Callable[..., Any] | None = None) -> None:
        self._opener = opener or urlopen

    @staticmethod
    def _validate_jurisdiction(request: AcquisitionRequest) -> None:
        state = str(request.parameters.get("state") or "CO").strip().upper()
        county = str(request.parameters.get("county") or "Logan").strip().casefold()
        if state != "CO" or county not in {"logan", "logan county"}:
            raise ProviderError("Logan County owner discovery requires state=CO and county=Logan")

    @staticmethod
    def _required_owner(request: AcquisitionRequest) -> str:
        for name in ("owner_name", "owner", "name"):
            value = request.parameters.get(name)
            if value is not None and str(value).strip():
                return str(value).strip()
        raise ProviderError("Logan County owner discovery requires owner_name")

    @staticmethod
    def _artifact_path(request: AcquisitionRequest, body: bytes) -> Path:
        digest = hashlib.sha256(body).hexdigest()
        return request.archive_root / "logan-county" / request.job_id / f"assessor-search-{digest[:12]}.html"

    @staticmethod
    def _looks_like_search_response(body: bytes) -> bool:
        sample = body[:300_000].decode("utf-8", errors="ignore").casefold()
        return (
            "logan county assessor" in sample
            and ("parcel search results" in sample or "no matches found" in sample)
            and "<html" in sample
        )

    @staticmethod
    def _property_candidates(request: AcquisitionRequest, body: bytes) -> list[dict[str, Any]]:
        search_variant = LoganCountyProvider._required_owner(request)
        canonical_name = str(request.parameters.get("canonical_owner_name") or search_variant).strip()
        owner_definition_id = str(request.parameters.get("owner_definition_id") or "unspecified-owner-definition").strip()
        owner_id = str(request.parameters.get("owner_id") or "unspecified-owner").strip()
        candidates: list[dict[str, Any]] = []
        for row in _result_rows(body, "Logan County property search"):
            observed = row["owner name"]
            basis = owner_match_basis(observed, search_variant)
            if basis is None:
                continue
            parcel = row["parcel id"] or None
            address = " ".join((row["site address"] or "").split()) or None
            candidates.append({
                "title": f"Logan County candidate {parcel}",
                "summary": "Logan County Assessor owner-search result requiring owner-match review.",
                "source_artifact_index": 0,
                "jurisdiction": {"state": "CO", "county": "Logan"},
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

    @staticmethod
    def _required_parcel(request: AcquisitionRequest) -> str:
        value = request.parameters.get("parcel_number") or request.parameters.get("parcel")
        parcel = re.sub(r"[^0-9A-Za-z]+", "", str(value or ""))
        if not parcel:
            raise ProviderError("Logan County parcel acquisition requires parcel_number")
        return parcel

    @staticmethod
    def _looks_like_parcel_response(body: bytes, parcel: str) -> bool:
        sample = _page_text(body[:400_000]).casefold()
        return (
            "logan county assessor" in sample
            and f"parcel {parcel}".casefold() in sample
            and "parcel summary" in sample
            and "legal description" in sample
            and "acreage" in sample
        )

    @staticmethod
    def _parcel_artifact_path(request: AcquisitionRequest, body: bytes, parcel: str) -> Path:
        digest = hashlib.sha256(body).hexdigest()
        return request.archive_root / "logan-county" / request.job_id / f"parcel-{parcel}-{digest[:12]}.html"

    @staticmethod
    def _parcel_candidate(request: AcquisitionRequest, body: bytes, parcel: str) -> dict[str, Any]:
        text = _page_text(body)
        acreage = _parse_acreage(text)
        location = _extract_between(text, "Location", "Use Code")
        neighborhood = _extract_between(text, "Neighborhood", "Legal Description")
        legal = _extract_between(text, "Legal Description", "Click map to navigate")
        status, notes = _classification_from_detail(text)

        owner_matches = list(request.parameters.get("owner_matches") or [])
        if not owner_matches:
            raise ProviderError("Logan County parcel acquisition requires owner_matches for owner-evidence reconciliation")
        observed_names: list[str] = []
        normalized_text = text.casefold()
        for match in owner_matches:
            observed = str(match.get("observed_name") or match.get("search_variant") or "").strip()
            if not observed:
                raise ProviderError("Logan County parcel owner_matches require observed_name or search_variant")
            if observed.casefold() not in normalized_text:
                raise ProviderError(
                    f"Logan County parcel {parcel} no longer shows expected owner {observed!r}; manual review required"
                )
            observed_names.append(observed)

        matches = [{
            "owner_definition_id": str(item["owner_definition_id"]),
            "owner_id": str(item["owner_id"]),
            "canonical_name": str(item["canonical_name"]),
            "search_variant": str(item.get("search_variant") or item.get("observed_name") or item["canonical_name"]),
            "match_basis": "normalized_variant",
        } for item in owner_matches]

        return {
            "title": f"Logan County parcel {parcel}",
            "summary": "Logan County Assessor parcel-detail record for a reviewed owner-discovery candidate.",
            "source_artifact_index": 0,
            "jurisdiction": {"state": "CO", "county": "Logan"},
            "ownership": {"observed_names": observed_names, "matches": matches},
            "identifiers": {
                "parcel_number": parcel,
                "account_number": None,
                "schedule_number": None,
                "source_record_identifier": parcel,
            },
            "property": {
                "property_address": location,
                "legal_description": legal,
                "property_class": neighborhood,
                "acreage": acreage,
            },
            "classification": {
                "dryland_farm_status": status,
                "rental_status": "unknown",
                "notes": notes,
            },
            "open_questions": [
                "Reconcile recorded acquisition/disposition history for dated ownership snapshots.",
            ],
            "review_notes": [
                "Parcel-detail acreage, legal description, and assessor land classification were archived from the official Logan County Assessor page."
            ],
        }

    def search_parcel(self, request: AcquisitionRequest) -> AcquisitionResult:
        self._validate_jurisdiction(request)
        parcel = self._required_parcel(request)
        url = f"{PARCEL_BASE_URL}/{quote(parcel, safe='')}"
        metadata = {
            "authority": "Logan County Assessor",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": "parcel_number",
            "query_value": parcel,
            "request_url": url,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "terms_note": "Logan County official Assessor Public Records Search parcel-detail page.",
            "verification_note": "Parcel detail enriches an already-discovered owner candidate; publication eligibility remains separately reviewed.",
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = (Path("logan-county") / request.job_id).as_posix()
            return AcquisitionResult("completed", f"Would request Logan County Assessor parcel detail for parcel_number={parcel}", metadata=metadata)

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
            raise ProviderError(f"Logan County parcel detail returned HTTP {exc.code}", retryable=retryable) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach Logan County parcel detail: {exc}", retryable=True) from exc

        if status >= 400:
            raise ProviderError(f"Logan County parcel detail returned HTTP {status}", retryable=status >= 500)
        if not body:
            raise ProviderError("Logan County parcel detail returned an empty response", retryable=True)
        if not self._looks_like_parcel_response(body, parcel):
            raise ProviderSchemaError(
                "Logan County parcel-detail response did not match the expected assessor page; "
                "the upstream format or access behavior may have changed"
            )

        target = self._parcel_artifact_path(request, body, parcel)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if target.read_bytes() != body:
                raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {target}")
        else:
            target.write_bytes(body)

        candidate = self._parcel_candidate(request, body, parcel)
        metadata.update({
            "response_url": final_url,
            "http_status": status,
            "content_type": content_type or "text/html",
            "response_sha256": hashlib.sha256(body).hexdigest(),
            "response_size_bytes": len(body),
            "archive_versioning": "content-addressed",
            "parcel_number": parcel,
            "acreage": (candidate.get("property") or {}).get("acreage"),
            "legal_description": (candidate.get("property") or {}).get("legal_description"),
            "property_class": (candidate.get("property") or {}).get("property_class"),
            "dryland_farm_status": (candidate.get("classification") or {}).get("dryland_farm_status"),
        })
        return AcquisitionResult(
            "completed",
            f"Archived Logan County Assessor parcel detail for parcel_number={parcel}",
            artifacts=[target],
            metadata=metadata,
            property_candidates=[candidate],
        )

    def search_property_owner(self, request: AcquisitionRequest) -> AcquisitionResult:
        self._validate_jurisdiction(request)
        owner = self._required_owner(request)
        url = f"{SEARCH_BASE_URL}/{quote(owner, safe='')}"
        metadata = {
            "authority": "Logan County Assessor",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": "owner_name",
            "query_value": owner,
            "request_url": url,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "terms_note": "Logan County official Assessor Public Records Search; public interface behavior may change.",
            "verification_note": "Acquisition archives source results and does not confirm owner identity or publication eligibility.",
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = (Path("logan-county") / request.job_id).as_posix()
            return AcquisitionResult(
                "completed",
                f"Would request Logan County Assessor property search for owner_name={owner}",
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
            raise ProviderError(f"Logan County property search returned HTTP {exc.code}", retryable=retryable) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach Logan County property search: {exc}", retryable=True) from exc

        if status >= 400:
            raise ProviderError(f"Logan County property search returned HTTP {status}", retryable=status >= 500)
        if not body:
            raise ProviderError("Logan County property search returned an empty response", retryable=True)
        if not self._looks_like_search_response(body):
            raise ProviderSchemaError(
                "Logan County property-search response did not match the expected assessor results page; "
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
            f"Archived Logan County Assessor property search for owner_name={owner}",
            artifacts=[target],
            metadata=metadata,
            property_candidates=candidates,
        )
