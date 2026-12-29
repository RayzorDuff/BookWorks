#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .html_results import visible_text
from .public_document import PublicDocumentProvider, USER_AGENT


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[dict[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href")
        if href:
            self._href = href
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href is not None:
            self.links.append({"href": self._href, "text": " ".join("".join(self._text).split())})
            self._href = None
            self._text = []


class PublicFrontStepsLibraryProvider(AcquisitionProvider):
    """Archive public FRONTSTEPS folder pages and the current documents they expose."""

    name = "public-frontsteps-library"
    version = "1"
    supported_operations = ("download_dataset",)

    def __init__(self, opener: Callable[..., Any] | None = None) -> None:
        self._opener = opener or urlopen

    @staticmethod
    def _required_text(parameters: dict[str, Any], name: str) -> str:
        value = str(parameters.get(name) or "").strip()
        if not value:
            raise ProviderError(f"Parameter '{name}' is required")
        return value

    @staticmethod
    def _allowed_hosts(parameters: dict[str, Any]) -> set[str]:
        raw = parameters.get("allowed_hosts")
        if not isinstance(raw, list) or not raw:
            raise ProviderError("Parameter 'allowed_hosts' must be a non-empty list")
        return {str(value).strip().lower() for value in raw if str(value).strip()}

    @staticmethod
    def _rules(parameters: dict[str, Any]) -> list[dict[str, Any]]:
        raw = parameters.get("selection_rules")
        if not isinstance(raw, list) or not raw:
            raise ProviderError("selection_rules must be a non-empty list")
        rules: list[dict[str, Any]] = []
        ids: set[str] = set()
        for item in raw:
            if not isinstance(item, dict):
                raise ProviderError("Each selection rule must be a mapping")
            rule_id = str(item.get("id") or "").strip()
            pattern = str(item.get("include_regex") or "").strip()
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,63}", rule_id):
                raise ProviderError(f"Invalid selection-rule id: {rule_id!r}")
            if rule_id in ids:
                raise ProviderError(f"Duplicate selection-rule id: {rule_id}")
            ids.add(rule_id)
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ProviderError(f"Invalid include_regex for {rule_id}: {exc}") from exc
            rules.append(
                {
                    "id": rule_id,
                    "title": str(item.get("title") or rule_id),
                    "include_regex": pattern,
                    "required": bool(item.get("required", True)),
                }
            )
        return rules

    def _fetch(self, url: str, allowed_hosts: set[str], accept: str, timeout: int = 60) -> tuple[bytes, str, str, int]:
        PublicDocumentProvider._validate_public_https_url(url, allowed_hosts)
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept, "Accept-Language": "en-US,en;q=0.8"})
        try:
            response = self._opener(req, timeout=timeout)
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
            raise ProviderError(f"FRONTSTEPS public source returned HTTP {exc.code}", retryable=exc.code >= 500 or exc.code in {408, 429}) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach FRONTSTEPS public source: {exc}", retryable=True) from exc
        if status >= 400:
            raise ProviderError(f"FRONTSTEPS public source returned HTTP {status}", retryable=status >= 500)
        if not body:
            raise ProviderError("FRONTSTEPS public source returned an empty response", retryable=True)
        final_host = (urlparse(final_url).hostname or "").lower()
        if final_host not in allowed_hosts:
            raise ProviderError(f"FRONTSTEPS public source redirected to non-allowlisted host {final_host!r}")
        content_type = str(headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
        return body, final_url, content_type, status

    @staticmethod
    def _archive(path: Path, body: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_bytes() != body:
            raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {path}")
        if not path.exists():
            path.write_bytes(body)
        return path

    @staticmethod
    def _natural_key(value: str) -> tuple[tuple[int, Any], ...]:
        parts = re.split(r"(\d+(?:\.\d+)*)", value.lower())
        key: list[tuple[int, Any]] = []
        for part in parts:
            if re.fullmatch(r"\d+(?:\.\d+)*", part or ""):
                key.append((1, tuple(int(piece) for piece in part.split("."))))
            else:
                key.append((0, part))
        return tuple(key)

    @staticmethod
    def _optional_text(parameters: dict[str, Any], name: str) -> str | None:
        value = str(parameters.get(name) or "").strip()
        return value or None

    def _discover_folder(
        self,
        *,
        root_url: str,
        folder_name_regex: str,
        allowed_hosts: set[str],
    ) -> tuple[str, bytes, str, int]:
        PublicDocumentProvider._validate_public_https_url(root_url, allowed_hosts)
        try:
            regex = re.compile(folder_name_regex)
        except re.error as exc:
            raise ProviderError(f"Invalid folder_name_regex: {exc}") from exc

        body, response_url, content_type, status = self._fetch(
            root_url,
            allowed_hosts,
            "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
        )
        if content_type and content_type not in {"text/html", "application/xhtml+xml"}:
            raise ProviderError(f"FRONTSTEPS folder index returned {content_type!r}, expected HTML")
        parser = _LinkParser()
        parser.feed(body.decode("utf-8", errors="replace"))
        matches: list[tuple[str, str]] = []
        for link in parser.links:
            if not regex.search(link["text"]):
                continue
            absolute = urljoin(response_url, link["href"])
            host = (urlparse(absolute).hostname or "").lower()
            if host not in allowed_hosts:
                continue
            if "/public/folders/" not in urlparse(absolute).path:
                continue
            matches.append((link["text"], absolute))
        if not matches:
            raise ProviderError(
                f"Could not locate FRONTSTEPS public folder matching {folder_name_regex!r} from {root_url}"
            )
        matches.sort(key=lambda item: self._natural_key(f"{item[0]} {item[1]}"), reverse=True)
        return matches[0][1], body, response_url, status

    def download_dataset(self, request: AcquisitionRequest) -> AcquisitionResult:
        allowed_hosts = self._allowed_hosts(request.parameters)
        rules = self._rules(request.parameters)
        authority = str(request.parameters.get("authority") or "public FRONTSTEPS source").strip()
        title = str(request.parameters.get("title") or request.job_id).strip()

        folder_url = self._optional_text(request.parameters, "folder_url")
        root_url = self._optional_text(request.parameters, "root_url")
        folder_name_regex = self._optional_text(request.parameters, "folder_name_regex")
        using_discovery = bool(root_url or folder_name_regex)
        if folder_url and using_discovery:
            raise ProviderError("Specify either folder_url or root_url + folder_name_regex, not both")
        if not folder_url and not (root_url and folder_name_regex):
            raise ProviderError("Specify folder_url or both root_url and folder_name_regex")
        if bool(root_url) != bool(folder_name_regex):
            raise ProviderError("root_url and folder_name_regex must be supplied together")
        if folder_url:
            PublicDocumentProvider._validate_public_https_url(folder_url, allowed_hosts)

        metadata: dict[str, Any] = {
            "authority": authority,
            "title": title,
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "folder_url": folder_url,
            "root_url": root_url,
            "folder_name_regex": folder_name_regex,
            "selection_basis": "highest natural-sort current public filename among links matching each explicit rule",
            "selection_rule_ids": [rule["id"] for rule in rules],
        }
        if request.dry_run:
            message = (
                f"Would discover and inspect FRONTSTEPS public folder: {title}"
                if using_discovery
                else f"Would inspect FRONTSTEPS public folder: {title}"
            )
            return AcquisitionResult("completed", message, metadata=metadata)

        discovery_artifact: Path | None = None
        discovery_metadata: dict[str, Any] | None = None
        if using_discovery:
            assert root_url is not None and folder_name_regex is not None
            folder_url, discovery_body, discovery_response_url, discovery_status = self._discover_folder(
                root_url=root_url,
                folder_name_regex=folder_name_regex,
                allowed_hosts=allowed_hosts,
            )
            discovery_sha = hashlib.sha256(discovery_body).hexdigest()
            archive_dir = request.archive_root / self.name / request.job_id
            discovery_artifact = self._archive(
                archive_dir / f"folder-index-{discovery_sha[:12]}.html",
                discovery_body,
            )
            discovery_metadata = {
                "root_url": root_url,
                "response_url": discovery_response_url,
                "folder_name_regex": folder_name_regex,
                "resolved_folder_url": folder_url,
                "sha256": discovery_sha,
                "size_bytes": len(discovery_body),
                "http_status": discovery_status,
            }
            metadata["folder_url"] = folder_url
            metadata["resolved_folder_url"] = folder_url

        assert folder_url is not None
        page_body, page_url, page_type, page_status = self._fetch(
            folder_url,
            allowed_hosts,
            "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
        )
        if page_type and page_type not in {"text/html", "application/xhtml+xml"}:
            raise ProviderError(f"FRONTSTEPS folder returned {page_type!r}, expected HTML")
        page_text = page_body.decode("utf-8", errors="replace")
        parser = _LinkParser()
        parser.feed(page_text)
        candidates: list[dict[str, str]] = []
        for link in parser.links:
            absolute = urljoin(page_url, link["href"])
            host = (urlparse(absolute).hostname or "").lower()
            if host not in allowed_hosts:
                continue
            target = f"{link['text']} {urlparse(absolute).path}"
            if not re.search(r"\.pdf(?:$|\?)", absolute, re.IGNORECASE) and "evercondo-app.s3.amazonaws.com" not in host:
                continue
            candidates.append({"text": link["text"], "url": absolute, "target": target})

        if not candidates and not re.search(
            r"\bno (?:files|documents)\b|\bfolder is empty\b", visible_text(page_text), flags=re.IGNORECASE
        ):
            raise ProviderSchemaError(
                "FRONTSTEPS folder page exposes no document links and no empty-folder message"
            )

        archive_dir = request.archive_root / self.name / request.job_id
        page_sha = hashlib.sha256(page_body).hexdigest()
        page_path = self._archive(archive_dir / f"folder-{page_sha[:12]}.html", page_body)
        artifacts = ([discovery_artifact] if discovery_artifact is not None else []) + [page_path]
        selections: list[dict[str, Any]] = []
        missing_required: list[str] = []

        for rule in rules:
            regex = re.compile(rule["include_regex"])
            matches = [candidate for candidate in candidates if regex.search(candidate["target"])]
            matches.sort(key=lambda item: self._natural_key(item["target"]), reverse=True)
            if not matches:
                selections.append({"rule_id": rule["id"], "title": rule["title"], "required": rule["required"], "status": "not_found", "candidate_count": 0})
                if rule["required"]:
                    missing_required.append(rule["id"])
                continue
            chosen = matches[0]
            body, final_url, content_type, status = self._fetch(
                chosen["url"],
                allowed_hosts,
                "application/pdf,application/octet-stream;q=0.9,*/*;q=0.5",
                timeout=90,
            )
            if not (content_type == "application/pdf" or body.startswith(b"%PDF")):
                raise ProviderError(f"Selected FRONTSTEPS document {rule['id']} did not return PDF content")
            digest = hashlib.sha256(body).hexdigest()
            target = self._archive(archive_dir / "selected" / f"{rule['id']}-{digest[:12]}.pdf", body)
            artifacts.append(target)
            selections.append(
                {
                    "rule_id": rule["id"],
                    "title": rule["title"],
                    "required": rule["required"],
                    "status": "selected",
                    "link_text": chosen["text"],
                    "selected_url": final_url,
                    "selected_sha256": digest,
                    "selected_size_bytes": len(body),
                    "candidate_count": len(matches),
                    "http_status": status,
                }
            )

        manifest = {
            "record_type": "public_frontsteps_library_acquisition",
            "job_id": request.job_id,
            "authority": authority,
            "title": title,
            "folder_url": folder_url,
            "acquired_at": datetime.now(timezone.utc).isoformat(),
            "folder_discovery": discovery_metadata,
            "folder_page": {"url": page_url, "sha256": page_sha, "size_bytes": len(page_body), "http_status": page_status},
            "selection_basis": metadata["selection_basis"],
            "selection_rules": rules,
            "selections": selections,
            "missing_required_rule_ids": missing_required,
            "limitations": [
                "The provider selects from the documents currently exposed by the public folder page; it does not infer legal applicability from publication alone.",
                "Signed document URLs may expire, so the stable folder URL and content checksum are retained with each acquisition.",
                "Selected governing documents require substantive review before statements are promoted into a publication.",
            ],
        }
        manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8") + b"\n"
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        manifest_path = self._archive(archive_dir / f"manifest-{manifest_sha[:12]}.json", manifest_bytes)
        artifacts.append(manifest_path)

        metadata.update(
            {
                "folder_response_url": page_url,
                "folder_sha256": page_sha,
                "candidate_link_count": len(candidates),
                "selected_count": sum(1 for item in selections if item["status"] == "selected"),
                "missing_required_rule_ids": missing_required,
            }
        )
        status = "partial" if missing_required else "completed"
        message = (
            f"Archived FRONTSTEPS folder and {metadata['selected_count']} selected document(s)"
            if not missing_required
            else f"Archived FRONTSTEPS folder with missing required document rule(s): {', '.join(missing_required)}"
        )
        return AcquisitionResult(status, message, artifacts=artifacts, metadata=metadata)
