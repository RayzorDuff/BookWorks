#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from http.cookiejar import CookieJar
from pathlib import Path, PurePosixPath
import re
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import HTTPCookieProcessor, Request, build_opener
import zipfile

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError
from .public_document import USER_AGENT


@dataclass(frozen=True)
class _Candidate:
    path: str
    modified_at: str
    modified_tuple: tuple[int, int, int, int, int, int]
    size_bytes: int
    sha256: str


class PublicSharePointLibraryProvider(AcquisitionProvider):
    """Archive a publicly shared SharePoint folder as a ZIP and select current PDFs.

    This provider intentionally does not use Microsoft Graph. Microsoft documents
    that the SharePoint Shares API requires authentication even for anonymously
    shared content. Instead, this provider uses the same browser-facing shared
    folder URL exposed by the public authority and requests the folder download.

    The complete downloaded ZIP is retained. Selection rules identify the newest
    matching PDF by the ZIP entry timestamp, while the manifest preserves every
    candidate and the basis for selection. If SharePoint redirects to Microsoft
    sign-in, the provider fails closed rather than importing browser credentials.
    An explicit BOOKWORKS_SHAREPOINT_SOURCE_ZIP execution-time override may be
    used to ingest a folder ZIP downloaded interactively from the recorded share
    URL; this preserves the normal acquisition/archive/catalog workflow without
    storing browser cookies, credentials, or machine-local paths in Git.
    """

    name = "public-sharepoint-library"
    version = "2"
    supported_operations = ("download_dataset",)

    def __init__(self, opener: Callable[..., Any] | None = None) -> None:
        if opener is None:
            cookie_jar = CookieJar()
            opener_obj = build_opener(HTTPCookieProcessor(cookie_jar))
            self._opener = opener_obj.open
        else:
            self._opener = opener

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
    def _validate_share_url(url: str, allowed_hosts: set[str]) -> None:
        parsed = urlparse(url)
        if parsed.scheme.lower() != "https":
            raise ProviderError("Public SharePoint acquisitions require HTTPS URLs")
        host = (parsed.hostname or "").lower()
        if host not in allowed_hosts:
            raise ProviderError(f"SharePoint URL host {host!r} is not present in allowed_hosts")
        if ".sharepoint.com" not in host:
            raise ProviderError("public-sharepoint-library requires a sharepoint.com host")

    @staticmethod
    def _download_urls(share_url: str) -> list[str]:
        parsed = urlparse(share_url)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        query["download"] = "1"
        query.pop("web", None)
        urls = [urlunparse(parsed._replace(query=urlencode(query)))]

        # Browser-shared folder links commonly use /:f:/s/<site>/<share-token>.
        # A second documented-in-practice download form improves compatibility
        # without requiring Graph or a tenant-specific API contract.
        match = re.fullmatch(r"/:f:/s/([^/]+)/([^/]+)", parsed.path)
        if match:
            site, token = match.groups()
            urls.append(
                f"https://{parsed.hostname}/sites/{site}/_layouts/15/download.aspx?share={token}"
            )
        return list(dict.fromkeys(urls))

    @staticmethod
    def _is_login_url(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return host.endswith("login.microsoftonline.com") or host.endswith("login.live.com")

    @staticmethod
    def _looks_like_zip(body: bytes, content_type: str) -> bool:
        return body.startswith(b"PK\x03\x04") or content_type in {
            "application/zip",
            "application/x-zip-compressed",
        }

    @staticmethod
    def _safe_zip_entries(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
        entries: list[zipfile.ZipInfo] = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            path = PurePosixPath(info.filename)
            if path.is_absolute() or ".." in path.parts:
                raise ProviderError(f"Unsafe path in SharePoint folder ZIP: {info.filename!r}")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ProviderError(f"Symlink entry is not permitted in SharePoint folder ZIP: {info.filename!r}")
            entries.append(info)
        return entries

    @staticmethod
    def _selection_rules(parameters: dict[str, Any]) -> list[dict[str, Any]]:
        raw = parameters.get("selection_rules")
        if not isinstance(raw, list) or not raw:
            raise ProviderError("Parameter 'selection_rules' must be a non-empty list")
        rules: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                raise ProviderError("Each selection rule must be a mapping")
            rule_id = str(item.get("id") or "").strip().lower()
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,63}", rule_id):
                raise ProviderError(f"Invalid selection rule id: {rule_id!r}")
            if rule_id in seen:
                raise ProviderError(f"Duplicate selection rule id: {rule_id}")
            seen.add(rule_id)
            include = str(item.get("include_regex") or "").strip()
            if not include:
                raise ProviderError(f"selection_rules[{rule_id}] requires include_regex")
            try:
                re.compile(include)
                if item.get("exclude_regex"):
                    re.compile(str(item["exclude_regex"]))
            except re.error as exc:
                raise ProviderError(f"Invalid regex for selection rule {rule_id}: {exc}") from exc
            rules.append(
                {
                    "id": rule_id,
                    "include_regex": include,
                    "exclude_regex": str(item.get("exclude_regex") or ""),
                    "required": bool(item.get("required", True)),
                    "title": str(item.get("title") or rule_id),
                }
            )
        return rules

    @staticmethod
    def _browser_source_zip() -> Path | None:
        raw = os.environ.get("BOOKWORKS_SHAREPOINT_SOURCE_ZIP", "").strip()
        if not raw:
            return None
        path = Path(raw).expanduser().resolve()
        if not path.is_file():
            raise ProviderError(f"BOOKWORKS_SHAREPOINT_SOURCE_ZIP does not name a file: {path}")
        try:
            with zipfile.ZipFile(path) as zf:
                # Force central-directory parsing now so a corrupt/non-ZIP file fails
                # before anything is copied into the acquisition archive.
                zf.infolist()
        except (OSError, zipfile.BadZipFile) as exc:
            raise ProviderError(f"BOOKWORKS_SHAREPOINT_SOURCE_ZIP is not a readable ZIP: {path.name}") from exc
        return path

    @staticmethod
    def _read_browser_source_zip(path: Path) -> tuple[bytes, dict[str, Any]]:
        body = path.read_bytes()
        if not body:
            raise ProviderError(f"Browser-assisted SharePoint ZIP is empty: {path.name}")
        return body, {
            "acquisition_mode": "browser-assisted-local-zip",
            "source_zip_filename": path.name,
            "source_zip_sha256": hashlib.sha256(body).hexdigest(),
            "source_zip_size_bytes": len(body),
            "authentication_note": (
                "Source ZIP was downloaded interactively by the user from the job's SharePoint share URL; "
                "BookWorks did not read browser cookies or persist Microsoft credentials."
            ),
        }

    def _fetch_zip(self, share_url: str, allowed_hosts: set[str]) -> tuple[bytes, dict[str, Any]]:
        errors: list[str] = []
        for download_url in self._download_urls(share_url):
            request = Request(
                download_url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/zip,application/octet-stream,*/*;q=0.5",
                    "Accept-Language": "en-US,en;q=0.8",
                },
            )
            try:
                response = self._opener(request, timeout=90)
                try:
                    body = response.read()
                    status = int(getattr(response, "status", 200))
                    headers = getattr(response, "headers", {})
                    final_url = response.geturl() if hasattr(response, "geturl") else download_url
                finally:
                    close = getattr(response, "close", None)
                    if close:
                        close()
            except HTTPError as exc:
                errors.append(f"HTTP {exc.code} from {download_url}")
                continue
            except (URLError, TimeoutError, OSError) as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
                continue

            if self._is_login_url(final_url):
                errors.append("SharePoint redirected the public-folder request to Microsoft sign-in")
                continue
            final_host = (urlparse(final_url).hostname or "").lower()
            if final_host not in allowed_hosts:
                errors.append(f"redirected to non-allowlisted host {final_host!r}")
                continue
            if status >= 400:
                errors.append(f"HTTP {status} from {download_url}")
                continue
            content_type = str(headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
            if not body:
                errors.append(f"empty response from {download_url}")
                continue
            if not self._looks_like_zip(body, content_type):
                errors.append(
                    f"response from {download_url} was {content_type or 'unknown content type'}, not a ZIP folder download"
                )
                continue
            return body, {
                "download_url": download_url,
                "response_url": final_url,
                "http_status": status,
                "content_type": content_type or "application/zip",
            }

        detail = "; ".join(errors) or "no compatible SharePoint folder-download response"
        retryable = any(token in detail for token in ("Timeout", "HTTP 408", "HTTP 429", "HTTP 5"))
        raise ProviderError(
            "Could not acquire public SharePoint folder without authentication: " + detail,
            retryable=retryable,
        )

    def download_dataset(self, request: AcquisitionRequest) -> AcquisitionResult:
        share_url = self._required_text(request.parameters, "share_url")
        allowed_hosts = self._allowed_hosts(request.parameters)
        self._validate_share_url(share_url, allowed_hosts)
        rules = self._selection_rules(request.parameters)
        authority = str(request.parameters.get("authority") or "public SharePoint authority").strip()
        title = str(request.parameters.get("title") or request.job_id).strip()

        browser_zip = self._browser_source_zip()
        metadata: dict[str, Any] = {
            "authority": authority,
            "title": title,
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "share_url": share_url,
            "selection_basis": "newest ZIP entry timestamp among PDFs matching each explicit rule",
            "graph_api_used": False,
            "authentication_policy": (
                "anonymous browser-facing acquisition first; optional explicit browser-downloaded ZIP fallback; "
                "never read browser cookies or persist Microsoft credentials"
            ),
        }
        if request.dry_run:
            metadata["planned_download_urls"] = self._download_urls(share_url)
            metadata["selection_rule_ids"] = [rule["id"] for rule in rules]
            if browser_zip is not None:
                metadata.update({
                    "planned_acquisition_mode": "browser-assisted-local-zip",
                    "source_zip_filename": browser_zip.name,
                    "source_zip_sha256": hashlib.sha256(browser_zip.read_bytes()).hexdigest(),
                    "source_zip_size_bytes": browser_zip.stat().st_size,
                })
            return AcquisitionResult(
                "completed",
                f"Would download or inspect public SharePoint folder source: {title}",
                metadata=metadata,
            )

        if browser_zip is not None:
            body, response_meta = self._read_browser_source_zip(browser_zip)
        else:
            body, response_meta = self._fetch_zip(share_url, allowed_hosts)
        zip_sha = hashlib.sha256(body).hexdigest()
        archive_dir = request.archive_root / self.name / request.job_id
        archive_dir.mkdir(parents=True, exist_ok=True)
        zip_path = archive_dir / f"folder-{zip_sha[:12]}.zip"
        if zip_path.exists():
            if zip_path.read_bytes() != body:
                raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {zip_path}")
        else:
            zip_path.write_bytes(body)

        all_entries: list[dict[str, Any]] = []
        candidates: list[_Candidate] = []
        selected_artifacts: list[Path] = []
        selections: list[dict[str, Any]] = []
        missing_required: list[str] = []

        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            entries = self._safe_zip_entries(zf)
            for info in entries:
                data = zf.read(info)
                digest = hashlib.sha256(data).hexdigest()
                modified_tuple = tuple(info.date_time)
                modified_at = datetime(*modified_tuple, tzinfo=timezone.utc).isoformat()
                entry = {
                    "path": info.filename,
                    "size_bytes": len(data),
                    "sha256": digest,
                    "zip_modified_at": modified_at,
                    "is_pdf": info.filename.lower().endswith(".pdf"),
                }
                all_entries.append(entry)
                if entry["is_pdf"]:
                    candidates.append(
                        _Candidate(
                            path=info.filename,
                            modified_at=modified_at,
                            modified_tuple=modified_tuple,
                            size_bytes=len(data),
                            sha256=digest,
                        )
                    )

            for rule in rules:
                include_re = re.compile(rule["include_regex"])
                exclude_re = re.compile(rule["exclude_regex"]) if rule["exclude_regex"] else None
                matches = [
                    candidate
                    for candidate in candidates
                    if include_re.search(candidate.path)
                    and not (exclude_re and exclude_re.search(candidate.path))
                ]
                matches.sort(key=lambda item: (item.modified_tuple, item.path.lower()), reverse=True)
                if not matches:
                    selections.append(
                        {
                            "rule_id": rule["id"],
                            "title": rule["title"],
                            "required": rule["required"],
                            "status": "not_found",
                            "candidate_paths": [],
                        }
                    )
                    if rule["required"]:
                        missing_required.append(rule["id"])
                    continue

                chosen = matches[0]
                chosen_data = zf.read(chosen.path)
                suffix = Path(chosen.path).suffix.lower() or ".pdf"
                selected_path = archive_dir / "selected" / f"{rule['id']}-{chosen.sha256[:12]}{suffix}"
                selected_path.parent.mkdir(parents=True, exist_ok=True)
                if selected_path.exists():
                    if selected_path.read_bytes() != chosen_data:
                        raise ProviderError(f"Refusing to overwrite changed selected document: {selected_path}")
                else:
                    selected_path.write_bytes(chosen_data)
                selected_artifacts.append(selected_path)
                selections.append(
                    {
                        "rule_id": rule["id"],
                        "title": rule["title"],
                        "required": rule["required"],
                        "status": "selected",
                        "selected_path": chosen.path,
                        "selected_zip_modified_at": chosen.modified_at,
                        "selected_sha256": chosen.sha256,
                        "selected_size_bytes": chosen.size_bytes,
                        "candidate_paths": [match.path for match in matches],
                        "candidate_count": len(matches),
                    }
                )

        manifest = {
            "record_type": "public_sharepoint_library_acquisition",
            "job_id": request.job_id,
            "authority": authority,
            "title": title,
            "share_url": share_url,
            "acquired_at": datetime.now(timezone.utc).isoformat(),
            "folder_zip": {
                "sha256": zip_sha,
                "size_bytes": len(body),
                **response_meta,
            },
            "selection_basis": metadata["selection_basis"],
            "selection_rules": rules,
            "selections": selections,
            "missing_required_rule_ids": missing_required,
            "entries": all_entries,
            "limitations": [
                "ZIP entry timestamps are used only to select the newest matching item within the acquired public folder snapshot.",
                "Selection does not establish legal applicability; each selected document requires substantive review.",
                "The complete source ZIP is retained so selection can be reproduced and superseded versions remain inspectable.",
                (
                    "When acquisition_mode is browser-assisted-local-zip, BookWorks preserves and hashes the supplied folder ZIP "
                    "but cannot independently prove which interactive browser session produced it; the job share_url remains the asserted source."
                ),
            ],
        }
        manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        manifest_path = archive_dir / f"manifest-{manifest_sha[:12]}.json"
        manifest_path.write_bytes(manifest_bytes)

        metadata.update(response_meta)
        metadata.update(
            {
                "folder_zip_sha256": zip_sha,
                "entry_count": len(all_entries),
                "pdf_count": sum(1 for entry in all_entries if entry["is_pdf"]),
                "selected_count": len(selected_artifacts),
                "missing_required_rule_ids": missing_required,
                "selection_manifest": manifest_path.relative_to(request.archive_root).as_posix(),
            }
        )
        status = "partial" if missing_required else "completed"
        message = (
            f"Archived SharePoint folder and selected {len(selected_artifacts)} current document(s)"
            if not missing_required
            else f"Archived SharePoint folder; selected {len(selected_artifacts)} document(s), missing required rules: {', '.join(missing_required)}"
        )
        return AcquisitionResult(
            status,
            message,
            artifacts=[zip_path, manifest_path, *selected_artifacts],
            metadata=metadata,
        )
