#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import ipaddress
import mimetypes
from pathlib import Path
import re
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError


USER_AGENT = (
    "Mozilla/5.0 (compatible; BookWorks/3.2)"
)

_CONTENT_TYPE_EXTENSIONS = {
    "text/html": ".html",
    "text/plain": ".txt",
    "application/pdf": ".pdf",
    "application/json": ".json",
    "application/xml": ".xml",
    "text/xml": ".xml",
}


class PublicDocumentProvider(AcquisitionProvider):
    """Archive stable public web documents without extracting facts.

    Jobs must provide an HTTPS URL and an explicit host allowlist. The provider
    archives the response content-addressed and records retrieval metadata. It
    intentionally does not promote webpage/document statements to facts; that
    remains a separate review/normalization step.
    """

    name = "public-document"
    version = "1"
    supported_operations = ("download_document",)

    def __init__(self, opener: Callable[..., Any] | None = None) -> None:
        self._opener = opener or urlopen

    @staticmethod
    def _required_text(parameters: dict[str, Any], name: str) -> str:
        value = parameters.get(name)
        if value is None or not str(value).strip():
            raise ProviderError(f"Parameter '{name}' is required")
        return str(value).strip()

    @staticmethod
    def _allowed_hosts(parameters: dict[str, Any]) -> set[str]:
        raw = parameters.get("allowed_hosts")
        if not isinstance(raw, list) or not raw:
            raise ProviderError("Parameter 'allowed_hosts' must be a non-empty list")
        hosts = {str(value).strip().lower() for value in raw if str(value).strip()}
        if not hosts:
            raise ProviderError("Parameter 'allowed_hosts' must contain at least one host")
        return hosts

    @staticmethod
    def _validate_public_https_url(url: str, allowed_hosts: set[str]) -> None:
        parsed = urlparse(url)
        if parsed.scheme.lower() != "https":
            raise ProviderError("Public-document acquisitions require HTTPS URLs")
        host = (parsed.hostname or "").lower()
        if not host or host not in allowed_hosts:
            raise ProviderError(f"URL host {host!r} is not present in allowed_hosts")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return
        if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
            raise ProviderError("Public-document acquisitions may not target private/local addresses")

    @staticmethod
    def _content_type(headers: Any) -> str:
        raw = headers.get("Content-Type", "") if hasattr(headers, "get") else ""
        return str(raw).split(";", 1)[0].strip().lower()

    @staticmethod
    def _extension(url: str, content_type: str) -> str:
        if content_type in _CONTENT_TYPE_EXTENSIONS:
            return _CONTENT_TYPE_EXTENSIONS[content_type]
        suffix = Path(urlparse(url).path).suffix.lower()
        if suffix and re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
            return suffix
        guessed = mimetypes.guess_extension(content_type or "")
        if guessed and re.fullmatch(r"\.[a-z0-9]{1,8}", guessed):
            return guessed
        return ".bin"

    @staticmethod
    def _check_expected_type(parameters: dict[str, Any], content_type: str) -> None:
        raw = parameters.get("expected_content_types")
        if raw is None:
            return
        if not isinstance(raw, list) or not raw:
            raise ProviderError("expected_content_types must be a non-empty list when supplied")
        expected = [str(value).strip().lower() for value in raw if str(value).strip()]
        if not any(content_type == value or content_type.startswith(value.rstrip("*") ) for value in expected):
            raise ProviderError(
                f"Public document returned content type {content_type!r}; expected one of {expected}"
            )

    @staticmethod
    def _check_required_text(parameters: dict[str, Any], body: bytes, content_type: str) -> None:
        raw = parameters.get("required_text")
        if raw is None:
            return
        if not isinstance(raw, list):
            raise ProviderError("required_text must be a list when supplied")
        if not (content_type.startswith("text/") or content_type in {"application/json", "application/xml"}):
            raise ProviderError("required_text can only be used with textual responses")
        text = body.decode("utf-8", errors="ignore")
        missing = [str(value) for value in raw if str(value) not in text]
        if missing:
            raise ProviderError(
                "Public document response did not contain required text: " + ", ".join(missing)
            )

    def download_document(self, request: AcquisitionRequest) -> AcquisitionResult:
        url = self._required_text(request.parameters, "url")
        allowed_hosts = self._allowed_hosts(request.parameters)
        self._validate_public_https_url(url, allowed_hosts)
        authority = str(request.parameters.get("authority") or "public web source").strip()
        title = str(request.parameters.get("title") or request.job_id).strip()

        metadata = {
            "authority": authority,
            "title": title,
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "request_url": url,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": "Acquisition archives a public source response; factual extraction/reconciliation remains separate.",
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = (
                Path(self.name) / request.job_id
            ).as_posix()
            return AcquisitionResult(
                "completed",
                f"Would download public document: {title}",
                metadata=metadata,
            )

        http_request = Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/pdf,text/plain,application/json,application/xml;q=0.9,*/*;q=0.5",
                "Accept-Language": "en-US,en;q=0.8",
            },
        )
        try:
            response = self._opener(http_request, timeout=45)
            try:
                body = response.read()
                status = int(getattr(response, "status", 200))
                headers = getattr(response, "headers", {})
                final_url = response.geturl() if hasattr(response, "geturl") else url
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            retryable = exc.code >= 500 or exc.code in {408, 429}
            raise ProviderError(
                f"Public document returned HTTP {exc.code}: {url}", retryable=retryable
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach public document: {exc}", retryable=True) from exc

        if status >= 400:
            raise ProviderError(f"Public document returned HTTP {status}", retryable=status >= 500)
        if not body:
            raise ProviderError("Public document returned an empty response", retryable=True)

        final_host = (urlparse(final_url).hostname or "").lower()
        if final_host not in allowed_hosts:
            raise ProviderError(
                f"Public document redirected to non-allowlisted host {final_host!r}; add it explicitly before retrying"
            )

        content_type = self._content_type(headers)
        self._check_expected_type(request.parameters, content_type)
        self._check_required_text(request.parameters, body, content_type)

        digest = hashlib.sha256(body).hexdigest()
        extension = self._extension(final_url, content_type)
        target = request.archive_root / self.name / request.job_id / f"document-{digest[:12]}{extension}"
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
                "content_type": content_type or "application/octet-stream",
                "response_sha256": digest,
                "response_size_bytes": len(body),
                "archive_versioning": "content-addressed",
            }
        )
        return AcquisitionResult(
            "completed",
            f"Archived public document: {title}",
            artifacts=[target],
            metadata=metadata,
        )
