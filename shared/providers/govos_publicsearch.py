#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlparse
import json
import re
import shutil
import time

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError
from .html_results import visible_text


class _DocLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[dict[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href")
        if href and "/doc/" in href:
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


def _chrome_path() -> str:
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    for name in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    raise ProviderError("GovOS historical search requires Google Chrome or Chromium")


_BROWSER_ERROR_MARKERS = (
    "chrome-error://chromewebdata",
    "DNS_PROBE_",
    "ERR_NAME_NOT_RESOLVED",
    "ERR_CONNECTION_",
    "This site can’t be reached",
    "This site can't be reached",
)

_LOADING_MARKERS = (
    "<title>Loading Search Results...</title>",
    '"hasFetched":false',
    '"isLoading":true',
)

_EXPLICIT_ZERO_MARKERS = (
    "No results found",
    "No Results Found",
    "No records found",
    "No Records Found",
    "No documents found",
    "No Documents Found",
)

# "0 results" must be a whole count, not the tail of "10 results" or "1,000 results".
_ZERO_COUNT = re.compile(r"(?<![\d,.])0 [Rr]esults")


_NONZERO_COUNT = re.compile(r"(?<![\d,.])[1-9][\d,]* [Rr]esults?\b")


SearchRunner = Callable[[str, str, str, str, str], str]


def _capture_state(html: str) -> str:
    """Classify a GovOS result capture without treating dormant UI text as evidence."""
    if any(marker in html for marker in _BROWSER_ERROR_MARKERS):
        return "browser-error"
    parser = _DocLinkParser()
    parser.feed(html)
    if parser.links:
        return "documents"
    # GovOS ships dormant/hidden zero-result UI in the application shell. A
    # workspace that has not fetched must remain loading even if those strings
    # appear elsewhere in the HTML.
    if any(marker in html for marker in _LOADING_MARKERS):
        return "loading"
    # Only visible text counts: a marker left in scripts or hidden UI is not a zero result,
    # and a visible non-zero count without readable document links is a changed layout.
    text = visible_text(html)
    if not _NONZERO_COUNT.search(text) and (
        any(marker in text for marker in _EXPLICIT_ZERO_MARKERS) or _ZERO_COUNT.search(text)
    ):
        return "explicit-zero"
    return "unverified"


def _format_search_date(value: str) -> str:
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ProviderError(f"GovOS search date must use YYYY-MM-DD: {value!r}") from exc
    return parsed.strftime("%m/%d/%Y")


def _locate_date_input(page: Any, label: str) -> Any:
    """Use the accessible label first, then the stable visual-order fallback."""
    by_label = page.get_by_label(re.compile(rf"^{re.escape(label)}$", re.I))
    if by_label.count():
        return by_label.first
    text = page.get_by_text(label, exact=True)
    if text.count():
        return text.first.locator("xpath=following::input[1]")
    raise ProviderError(f"GovOS Advanced Search did not expose the {label!r} date input", retryable=True)


def _default_search_runner(base_url: str, term: str, role: str, start: str, end: str) -> str:
    """Drive GovOS Advanced Search through the same UI transition a human uses.

    Direct navigation to /results is insufficient: the GovOS client creates a
    workspace when the Search button is submitted. A network probe
    proved that opening the result URL directly leaves workspaceID undefined and
    never issues a search-data request.
    """
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ProviderError(
            "GovOS UI acquisition requires the Playwright Python package; run `make update-deps`",
            retryable=False,
        ) from exc

    if role not in {"grantor", "grantee"}:
        raise ProviderError(f"Unsupported GovOS party role: {role!r}")

    advanced_url = base_url.rstrip("/") + "/search/advanced"
    start_display = _format_search_date(start)
    end_display = _format_search_date(end)
    placeholder = re.compile(rf"Insert {role} name by pressing enter", re.I)

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=_chrome_path(),
                headless=True,
                args=["--disable-gpu", "--no-first-run", "--no-default-browser-check"],
            )
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 1000})
                page.goto(advanced_url, wait_until="domcontentloaded", timeout=30_000)

                party = page.get_by_placeholder(placeholder)
                if not party.count():
                    raise ProviderError(
                        f"GovOS Advanced Search did not expose the {role} party input",
                        retryable=True,
                    )
                party.first.fill(term)
                party.first.press("Enter")

                _locate_date_input(page, "Start date").fill(start_display)
                _locate_date_input(page, "End date").fill(end_display)

                search_button = page.get_by_role("button", name=re.compile(r"^Search$", re.I))
                if not search_button.count():
                    raise ProviderError("GovOS Advanced Search button was not found", retryable=True)
                search_button.first.click()

                try:
                    page.wait_for_url(re.compile(r"/results(?:[/?]|$)"), timeout=15_000)
                except PlaywrightTimeoutError:
                    # The content poll below captures the actual page state and
                    # produces the more useful retry reason.
                    pass

                deadline = time.monotonic() + 45.0
                last_html = ""
                while time.monotonic() < deadline:
                    last_html = page.content()
                    state = _capture_state(last_html)
                    if state in {"documents", "explicit-zero"}:
                        return last_html
                    if state == "browser-error":
                        raise ProviderError(
                            "GovOS browser reached a network/error page after Advanced Search submission",
                            retryable=True,
                        )
                    page.wait_for_timeout(500)
                state = _capture_state(last_html)
                raise ProviderError(
                    f"GovOS Advanced Search did not reach a reviewable result state (state={state})",
                    retryable=True,
                )
            finally:
                browser.close()
    except ProviderError:
        raise
    except PlaywrightTimeoutError as exc:
        raise ProviderError(f"GovOS Advanced Search timed out: {exc}", retryable=True) from exc
    except Exception as exc:
        raise ProviderError(f"GovOS Advanced Search browser failure: {type(exc).__name__}: {exc}", retryable=True) from exc


class GovOSPublicSearchProvider(AcquisitionProvider):
    name = "govos-publicsearch"
    version = "3"
    supported_operations = ("search_property_owner_history",)

    def __init__(self, search_runner: SearchRunner | None = None) -> None:
        self.search_runner = search_runner or _default_search_runner

    @staticmethod
    def _advanced_url(base_url: str) -> str:
        return base_url.rstrip("/") + "/search/advanced"

    @staticmethod
    def _parse_links(html: str, base_url: str) -> list[dict[str, str]]:
        parser = _DocLinkParser()
        parser.feed(html)
        seen: set[str] = set()
        rows: list[dict[str, str]] = []
        for row in parser.links:
            url = urljoin(base_url.rstrip("/") + "/", row["href"])
            if url in seen:
                continue
            seen.add(url)
            rows.append({"url": url, "text": row["text"]})
        return rows

    def search_property_owner_history(self, request: AcquisitionRequest) -> AcquisitionResult:
        params = request.parameters
        base_url = str(params.get("base_url") or "").strip()
        parsed_base = urlparse(base_url)
        host = (parsed_base.hostname or "").lower()
        supported_host = host.endswith(".publicsearch.us") or host.endswith(".ds.search.govos.com")
        if parsed_base.scheme != "https" or not supported_host:
            raise ProviderError(
                "GovOS historical search requires an https://*.publicsearch.us or "
                "https://*.ds.search.govos.com base_url"
            )
        start = str(params.get("start_date") or "1946-01-01")
        end = str(params.get("end_date") or datetime.now(timezone.utc).date().isoformat())
        owners = params.get("owners") or []
        if not isinstance(owners, list) or not owners:
            raise ProviderError("GovOS historical search requires parameters.owners")

        planned: list[dict[str, str]] = []
        for owner in owners:
            if not isinstance(owner, dict):
                continue
            canonical = str(owner.get("canonical_name") or "").strip()
            variants = [str(v).strip() for v in owner.get("search_variants") or [] if str(v).strip()]
            if canonical and canonical not in variants:
                variants.insert(0, canonical)
            for role in ("grantee", "grantor"):
                for variant in variants:
                    planned.append(
                        {
                            "owner": canonical,
                            "variant": variant,
                            "role": role,
                            "url": self._advanced_url(base_url),
                        }
                    )
        if request.dry_run:
            return AcquisitionResult(
                "completed",
                f"Would run {len(planned)} GovOS Advanced Search owner/role query(ies)",
                metadata={"planned_searches": planned, "start_date": start, "end_date": end},
            )

        job_dir = request.archive_root / self.name / request.job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        artifacts: list[Path] = []
        searches: list[dict[str, Any]] = []
        all_docs: dict[str, dict[str, str]] = {}
        for idx, item in enumerate(planned, start=1):
            html = self.search_runner(base_url, item["variant"], item["role"], start, end)
            capture_state = _capture_state(html)
            if capture_state not in {"documents", "explicit-zero"}:
                raise ProviderError(
                    f"GovOS search capture is not reviewable for {item['variant']!r} as {item['role']} "
                    f"(state={capture_state})",
                    retryable=True,
                )
            html_path = job_dir / f"search-{idx:02d}-{item['role']}.html"
            html_path.write_text(html, encoding="utf-8")
            artifacts.append(html_path)
            docs = self._parse_links(html, base_url)
            for doc in docs:
                key = f"{item['role']}|{doc['url']}"
                all_docs.setdefault(key, {**doc, "party_role": item["role"]})
            searches.append(
                {
                    **item,
                    "capture_state": capture_state,
                    "result_document_count": len(docs),
                    "artifact": html_path.name,
                }
            )

        summary = {
            "record_type": "govos_historical_owner_search",
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "base_url": base_url,
            "search_mode": "advanced_party_role",
            "start_date": start,
            "end_date": end,
            "searches": searches,
            "documents": list(all_docs.values()),
            "interpretation": [
                "Each configured name variant is searched separately in the GovOS grantee and grantor fields.",
                "Grantee hits are acquisition leads and grantor hits are disposition leads; each instrument/property identity still requires review.",
                "A zero result applies only to the executed role, name variant, date range, department, and indexed GovOS search surface.",
            ],
        }
        summary_path = job_dir / "summary.json"
        summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
        artifacts.append(summary_path)
        return AcquisitionResult(
            "completed",
            f"Archived {len(planned)} GovOS Advanced Search owner/role query(ies); {len(all_docs)} unique role/document hit(s)",
            artifacts=artifacts,
            metadata={
                "search_count": len(planned),
                "unique_document_count": len({doc["url"] for doc in all_docs.values()}),
                "unique_role_document_count": len(all_docs),
                "start_date": start,
                "end_date": end,
                "base_url": base_url,
                "search_mode": "advanced_party_role",
                "review_required": True,
                "capture_states": [row["capture_state"] for row in searches],
            },
        )
