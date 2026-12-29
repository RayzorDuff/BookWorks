#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import http.cookiejar
from pathlib import Path
import re
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import HTTPCookieProcessor, Request, build_opener

try:
    from shared.property_discovery import normalize_owner_name, owner_match_basis
except ImportError:  # acquisition_queue.py imports providers with shared/ on sys.path
    from property_discovery import normalize_owner_name, owner_match_basis  # type: ignore

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .html_results import claims_results, has_data_table, says_no_results, visible_text


COUNTIES = {"cheyenne": "Cheyenne", "kimball": "Kimball", "deuel": "Deuel"}
SEARCH_URL = "https://www.nebraskaassessorsonline.us/search.aspx?county={county}"
USER_AGENT = "BookWorks/3.4"


@dataclass
class _Control:
    tag: str
    attrs: dict[str, str]

    @property
    def name(self) -> str | None:
        return self.attrs.get("name")

    @property
    def type(self) -> str:
        return (self.attrs.get("type") or "").lower()


class _SearchPageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, Any]] = []
        self._form: dict[str, Any] | None = None
        self.all_controls: list[_Control] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        attrs_dict = {str(k): str(v) for k, v in attrs if k and v is not None}
        if tag == "form":
            self._form = {"attrs": attrs_dict, "controls": []}
            return
        if tag not in {"input", "button", "select", "textarea"}:
            return
        control = _Control(tag=tag, attrs=attrs_dict)
        self.all_controls.append(control)
        if self._form is not None:
            self._form["controls"].append(control)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "form" and self._form is not None:
            self.forms.append(self._form)
            self._form = None


@dataclass
class _Cell:
    text: str
    links: list[dict[str, str]]


class _ResultTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[_Cell]]] = []
        self._table: list[list[_Cell]] | None = None
        self._row: list[_Cell] | None = None
        self._cell_parts: list[str] | None = None
        self._cell_links: list[dict[str, str]] | None = None
        self._href: str | None = None
        self._href_text: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell_parts = []
            self._cell_links = []
        elif tag == "a" and self._cell_parts is not None:
            href = dict(attrs).get("href")
            if href:
                self._href = href
                self._href_text = []

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if not text:
            return
        if self._cell_parts is not None:
            self._cell_parts.append(text)
        if self._href is not None:
            self._href_text.append(text)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "a" and self._href is not None and self._cell_links is not None:
            self._cell_links.append({"href": self._href, "text": " ".join(self._href_text)})
            self._href = None
            self._href_text = []
        elif tag in {"td", "th"} and self._row is not None and self._cell_parts is not None:
            self._row.append(_Cell(" ".join(self._cell_parts), list(self._cell_links or [])))
            self._cell_parts = None
            self._cell_links = None
        elif tag == "tr" and self._table is not None and self._row is not None:
            if self._row:
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            if self._table:
                self.tables.append(self._table)
            self._table = None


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


def _form_and_controls(html: str) -> tuple[dict[str, Any], list[_Control]]:
    parser = _SearchPageParser()
    parser.feed(html)
    if parser.forms:
        form = max(parser.forms, key=lambda f: len(f["controls"]))
        controls = list(form["controls"])
    else:
        form = {"attrs": {}, "controls": list(parser.all_controls)}
        controls = list(parser.all_controls)
    return form, controls


def discover_name_search(html: str) -> tuple[dict[str, str], dict[str, Any]]:
    """Discover the ASP.NET Name Contains submission controls."""
    form, controls = _form_and_controls(html)
    hidden: dict[str, str] = {}
    visible_text: list[_Control] = []
    submitters: list[_Control] = []

    for control in controls:
        if control.tag == "input" and control.type == "hidden" and control.name:
            hidden[control.name] = control.attrs.get("value", "")
        elif control.tag in {"input", "textarea"}:
            typ = control.type if control.tag == "input" else "text"
            if typ in {"", "text", "search"} and control.name:
                visible_text.append(control)
        if control.name and (
            (control.tag == "input" and control.type in {"submit", "image", "button"})
            or control.tag == "button"
        ):
            submitters.append(control)

    by_name = {c.name: c for c in visible_text if c.name}
    name_control = by_name.get("txtName")
    if name_control is None:
        if len(visible_text) < 4:
            raise ProviderError(
                "Nebraska Assessors Online search form no longer exposes the expected Name Contains control"
            )
        name_control = visible_text[2]

    submit_by_name = {c.name: c for c in submitters if c.name}
    submit = submit_by_name.get("btnSubmit3")
    if submit is None:
        if len(submitters) < 3:
            raise ProviderError(
                "Nebraska Assessors Online search form no longer exposes the expected Name Contains submit control"
            )
        submit = submitters[2]

    payload = dict(hidden)
    diagnostics: dict[str, Any] = {
        "form_action": form["attrs"].get("action"),
        "name_field": name_control.name,
        "name_control": name_control.attrs,
        "name_submit_control": submit.attrs,
        "hidden_field_names": sorted(hidden),
    }
    return payload, diagnostics


def add_search_values(payload: dict[str, str], diagnostics: dict[str, Any], surname: str) -> None:
    field = str(diagnostics.get("name_field") or "")
    submit = diagnostics.get("name_submit_control") or {}
    submit_name = str(submit.get("name") or "")
    if not field or not submit_name:
        raise ProviderError("Nebraska Assessors Online Name Contains controls are incomplete")
    payload[field] = surname
    typ = str(submit.get("type") or "").lower()
    if typ == "image":
        payload[f"{submit_name}.x"] = "1"
        payload[f"{submit_name}.y"] = "1"
    else:
        payload[submit_name] = str(submit.get("value") or "")


def discover_parcel_search(html: str) -> tuple[dict[str, str], dict[str, Any]]:
    """Discover the ASP.NET parcel-number search controls."""
    form, controls = _form_and_controls(html)
    hidden: dict[str, str] = {}
    by_name: dict[str, _Control] = {}
    submitters: dict[str, _Control] = {}
    for control in controls:
        if control.tag == "input" and control.type == "hidden" and control.name:
            hidden[control.name] = control.attrs.get("value", "")
        if control.name:
            by_name[control.name] = control
            if (
                (control.tag == "input" and control.type in {"submit", "image", "button"})
                or control.tag == "button"
            ):
                submitters[control.name] = control
    field = by_name.get("txtParcel")
    submit = submitters.get("btnSubmit1")
    if field is None or submit is None:
        raise ProviderError(
            "Nebraska Assessors Online search form no longer exposes the expected parcel-number controls"
        )
    return dict(hidden), {
        "form_action": form["attrs"].get("action"),
        "parcel_field": field.name,
        "parcel_submit_control": submit.attrs,
        "hidden_field_names": sorted(hidden),
    }


def add_parcel_search_values(payload: dict[str, str], diagnostics: dict[str, Any], parcel: str) -> None:
    field = str(diagnostics.get("parcel_field") or "")
    submit = diagnostics.get("parcel_submit_control") or {}
    submit_name = str(submit.get("name") or "")
    if not field or not submit_name:
        raise ProviderError("Nebraska Assessors Online parcel search controls are incomplete")
    payload[field] = parcel
    typ = str(submit.get("type") or "").lower()
    if typ == "image":
        payload[f"{submit_name}.x"] = "1"
        payload[f"{submit_name}.y"] = "1"
    else:
        payload[submit_name] = str(submit.get("value") or "")


def discover_datasheet_submit(html: str) -> tuple[dict[str, str], dict[str, Any]]:
    """Capture the parcel-detail ASP.NET state needed for the official Data Sheet action."""
    form, controls = _form_and_controls(html)
    hidden: dict[str, str] = {}
    submit: _Control | None = None
    for control in controls:
        if control.tag == "input" and control.type == "hidden" and control.name:
            hidden[control.name] = control.attrs.get("value", "")
        if control.name == "assessorhead1$imgDataSheet":
            submit = control
    if submit is None or not submit.name:
        raise ProviderError(
            "Nebraska Assessors Online parcel detail no longer exposes the expected Data Sheet action"
        )
    return dict(hidden), {
        "form_action": form["attrs"].get("action"),
        "datasheet_submit_control": submit.attrs,
        "hidden_field_names": sorted(hidden),
    }


def add_datasheet_submit(payload: dict[str, str], diagnostics: dict[str, Any]) -> None:
    submit = diagnostics.get("datasheet_submit_control") or {}
    submit_name = str(submit.get("name") or "")
    if not submit_name:
        raise ProviderError("Nebraska Assessors Online Data Sheet action is incomplete")
    typ = str(submit.get("type") or "").lower()
    if typ == "image":
        payload[f"{submit_name}.x"] = "1"
        payload[f"{submit_name}.y"] = "1"
    else:
        payload[submit_name] = str(submit.get("value") or "")


def datasheet_acreage_observations(html: str) -> list[dict[str, Any]]:
    """Return conservative acreage observations from a Data Sheet.

    The provider archives the full county record regardless of whether this parser
    recognizes its current presentation.  Numeric acreage values are only emitted
    when a table row or nearby text explicitly labels the value as acres/acreage;
    they are review leads, not automatically promoted parcel acreage.
    """
    parser = _ResultTableParser()
    parser.feed(html)
    observations: list[dict[str, Any]] = []
    seen: set[tuple[str, float]] = set()
    for table in parser.tables:
        for row in table:
            texts = [cell.text.strip() for cell in row if cell.text.strip()]
            if not texts:
                continue
            context = " | ".join(texts)
            if "acre" not in context.casefold():
                continue
            for match in re.finditer(r"(?<![0-9])([0-9]{1,4}(?:,[0-9]{3})*(?:\.[0-9]+)?)(?![0-9])", context):
                raw = match.group(1)
                try:
                    value = float(raw.replace(",", ""))
                except ValueError:
                    continue
                if value <= 0 or value > 100000:
                    continue
                key = (context, value)
                if key not in seen:
                    seen.add(key)
                    observations.append({"context": context, "acres": value})
    if observations:
        return observations

    text = _page_text(html)
    for match in re.finditer(
        r"(?i)(?:total\s+)?(?:deeded\s+)?(?:gis\s+)?acres?(?:age)?\s*[:#-]?\s*([0-9]{1,4}(?:,[0-9]{3})*(?:\.[0-9]+)?)",
        text,
    ):
        value = float(match.group(1).replace(",", ""))
        if 0 < value <= 100000:
            context = match.group(0)
            key = (context, value)
            if key not in seen:
                seen.add(key)
                observations.append({"context": context, "acres": value})
    return observations


def _header_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def result_rows(html: str) -> list[dict[str, Any]]:
    """Parse owner-search result rows and preserve propdetail links.

    Nebraska Assessors Online currently presents columns headed Parcel, Photo,
    Name, Parcel Address, and Legal. Header matching is semantic rather than
    position-only so harmless formatting changes do not silently shift fields.
    """
    parser = _ResultTableParser()
    parser.feed(html)
    rows: list[dict[str, Any]] = []
    for table in parser.tables:
        if not table:
            continue
        header_row = None
        parcel_index = name_index = legal_index = address_index = None
        for header_pos, candidate_header in enumerate(table):
            header = [_header_key(cell.text) for cell in candidate_header]
            candidate_parcel = next((i for i, h in enumerate(header) if h in {"parcel", "parcel id", "parcel number"}), None)
            candidate_name = next((i for i, h in enumerate(header) if h == "name" or h == "owner name"), None)
            if candidate_parcel is None or candidate_name is None:
                continue
            header_row = header_pos
            parcel_index = candidate_parcel
            name_index = candidate_name
            legal_index = next((i for i, h in enumerate(header) if h == "legal" or "legal description" in h), None)
            address_index = next((i for i, h in enumerate(header) if h in {"parcel address", "address"}), None)
            break
        if header_row is None or parcel_index is None or name_index is None:
            continue
        for cells in table[header_row + 1:]:
            if len(cells) <= max(parcel_index, name_index):
                continue
            parcel_cell = cells[parcel_index]
            parcel = parcel_cell.text.strip()
            detail_href = next(
                (link["href"] for link in parcel_cell.links if "propdetail.aspx" in link.get("href", "").casefold()),
                None,
            )
            if not parcel or not re.search(r"\d", parcel):
                continue
            observed = cells[name_index].text.strip()
            if not observed:
                continue
            rows.append({
                "parcel_number": parcel,
                "owner_name": observed,
                "parcel_address": cells[address_index].text.strip() if address_index is not None and len(cells) > address_index else "",
                "legal_description": cells[legal_index].text.strip() if legal_index is not None and len(cells) > legal_index else "",
                "detail_href": detail_href,
            })
    return rows


def _page_text(html: str) -> str:
    parser = _TextParser()
    parser.feed(html)
    return parser.collapsed()


def _looks_like_search_form(html: str) -> bool:
    text = _page_text(html).casefold()
    if "property search" not in text:
        return False
    try:
        _, diagnostics = discover_name_search(html)
    except ProviderError:
        return False
    return bool(diagnostics.get("name_field"))


def _looks_like_results(html: str, final_url: str | None = None) -> bool:
    """Recognize both populated and legitimate zero-result pages.

    Nebraska Assessors Online does not render every county's zero-result page
    with the same literal "Records Found" text.  A zero-result response is
    accepted only when it remains on the site's results.aspx route, retains
    the Nebraska Assessors Online identity, does not bounce back to the search
    form, and does not expose common server/application error markers.
    """
    text = _page_text(html).casefold()
    if "nebraska assessors online" not in text:
        return False
    if result_rows(html):
        return True
    if "records found" in text or "no records" in text:
        return True
    if final_url and "/results.aspx" in final_url.casefold():
        if _looks_like_search_form(html):
            return False
        error_markers = (
            "server error",
            "application error",
            "runtime error",
            "an error has occurred",
            "temporarily unavailable",
        )
        if any(marker in text for marker in error_markers):
            return False
        return True
    return False


def _is_results_header(cells: list[_Cell]) -> bool:
    header = [_header_key(cell.text) for cell in cells]
    return bool({"parcel", "parcel id", "parcel number"} & set(header)) and bool({"name", "owner name"} & set(header))


def _require_zero_result(html: str) -> None:
    """Fail unless a results page without readable rows positively shows that nothing matched.

    Some county zero-result pages carry no message at all, only the site name and
    the MIPS vendor footer. That chrome-only page is accepted when it has no data
    table, no detail link and no parcel-like number.
    """
    parser = _ResultTableParser()
    parser.feed(html)
    tables = [[[cell.text for cell in row] for row in table] for table in parser.tables]
    text = visible_text(html)
    says_zero = says_no_results(text) or bool(re.search(r"\bno records\b", text, flags=re.IGNORECASE))
    claims = claims_results(text)
    recognised = False
    for table in parser.tables:
        for position, row in enumerate(table):
            if not _is_results_header(row):
                continue
            recognised = True
            unread = [r for r in table[position + 1:] if not (len(r) == 1 and says_zero)]
            if unread:
                raise ProviderSchemaError("Nebraska Assessors Online results table has rows but none could be read")
            break
    if not claims:
        if recognised:
            return
        unrecognised = has_data_table(tables) or "propdetail.aspx" in html.casefold()
        if not unrecognised:
            if says_zero:
                return
            if "mips inc" in text.casefold() and not re.search(r"\d{6,}", text):
                return
    raise ProviderSchemaError(
        "Nebraska Assessors Online results page shows neither readable result rows nor a zero-result state"
    )


def _owner_configs(request: AcquisitionRequest) -> list[dict[str, Any]]:
    owners = request.parameters.get("owners")
    if not isinstance(owners, list) or not owners:
        raise ProviderError("Nebraska owner discovery requires a non-empty owners parameter")
    result: list[dict[str, Any]] = []
    for owner in owners:
        if not isinstance(owner, dict):
            raise ProviderError("Nebraska owner discovery owners entries must be mappings")
        owner_id = str(owner.get("owner_id") or "").strip()
        canonical = str(owner.get("canonical_name") or owner.get("canonical_owner_name") or "").strip()
        variants = [str(v).strip() for v in owner.get("search_variants") or [] if str(v).strip()]
        if not owner_id or not canonical or not variants:
            raise ProviderError("Each Nebraska owner entry requires owner_id, canonical_name, and search_variants")
        result.append({"owner_id": owner_id, "canonical_name": canonical, "search_variants": variants})
    return result


def _matches_for_owner_field(request: AcquisitionRequest, observed: str) -> list[dict[str, str]]:
    definition_id = str(request.parameters.get("owner_definition_id") or "").strip()
    if not definition_id:
        raise ProviderError("Nebraska owner discovery requires owner_definition_id")
    observed_norm = normalize_owner_name(observed)
    matches: list[dict[str, str]] = []
    for owner in _owner_configs(request):
        best: tuple[str, str] | None = None
        for variant in owner["search_variants"]:
            basis = owner_match_basis(observed, variant)
            if basis is None:
                variant_tokens = normalize_owner_name(variant).split()
                if variant_tokens and all(token in observed_norm.split() for token in variant_tokens):
                    basis = "manual_review"
            if basis is not None:
                best = (variant, basis)
                if basis in {"normalized_variant", "joint_owner_component"}:
                    break
        if best:
            matches.append({
                "owner_definition_id": definition_id,
                "owner_id": owner["owner_id"],
                "canonical_name": owner["canonical_name"],
                "search_variant": best[0],
                "match_basis": best[1],
            })
    return matches


class NebraskaAssessorsOnlineProvider(AcquisitionProvider):
    """Automated Nebraska county owner discovery through Nebraska Assessors Online.

    The site is an ASP.NET stateful form. BookWorks performs a GET to capture
    VIEWSTATE/cookies, submits the official Name Contains search, archives the
    result page, and follows result-page propdetail links in the same session so
    the county assessor detail evidence is preserved before the opaque links
    expire. Kimball/Deuel reviewed zero-result pages are durable acquisitions,
    not errors.
    """

    name = "nebraska-assessors-online"
    version = "2"
    supported_operations = ("search_property_owner", "search_parcel")

    def __init__(self, opener_factory: Callable[[], Any] | None = None) -> None:
        self._opener_factory = opener_factory or self._default_opener

    @staticmethod
    def _default_opener():
        jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(jar))
        opener.addheaders = [("User-Agent", USER_AGENT), ("Accept", "text/html,application/xhtml+xml")]
        return opener

    @staticmethod
    def _county(request: AcquisitionRequest) -> str:
        state = str(request.parameters.get("state") or "NE").strip().upper()
        county_raw = str(request.parameters.get("county") or "").strip()
        key = county_raw.casefold().removesuffix(" county").strip()
        if state != "NE" or key not in COUNTIES:
            raise ProviderError("Nebraska Assessors Online requires state=NE and county=Cheyenne, Kimball, or Deuel")
        return COUNTIES[key]

    @staticmethod
    def _surname(request: AcquisitionRequest) -> str:
        value = str(request.parameters.get("owner_name") or request.parameters.get("surname") or "").strip()
        if not value:
            raise ProviderError("Nebraska Assessors Online owner discovery requires owner_name or surname")
        return value

    @staticmethod
    def _artifact_path(request: AcquisitionRequest, label: str, body: bytes, suffix: str = "html") -> Path:
        digest = hashlib.sha256(body).hexdigest()[:12]
        return request.archive_root / "nebraska-assessors-online" / request.job_id / f"{label}-{digest}.{suffix}"

    @staticmethod
    def _archive(path: Path, body: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if path.read_bytes() != body:
                raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {path}")
        else:
            path.write_bytes(body)
        return path

    @staticmethod
    def _response(opener, request: Request) -> tuple[str, bytes, int, str]:
        try:
            response = opener.open(request, timeout=30)
            try:
                body = response.read()
                final_url = response.geturl() if hasattr(response, "geturl") else request.full_url
                status = int(getattr(response, "status", 200))
                headers = getattr(response, "headers", {})
                content_type = headers.get("Content-Type", "") if hasattr(headers, "get") else ""
                return final_url, body, status, content_type
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            retryable = exc.code >= 500 or exc.code in {408, 429}
            raise ProviderError(f"Nebraska Assessors Online returned HTTP {exc.code}", retryable=retryable) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ProviderError(f"Could not reach Nebraska Assessors Online: {exc}", retryable=True) from exc

    @staticmethod
    def _candidates(request: AcquisitionRequest, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        county = NebraskaAssessorsOnlineProvider._county(request)
        candidates: list[dict[str, Any]] = []
        for row in rows:
            matches = _matches_for_owner_field(request, row["owner_name"])
            if not matches:
                continue
            parcel = str(row["parcel_number"]).strip()
            notes = []
            if row.get("parcel_address"):
                notes.append(f"Owner-search result displayed parcel-address field: {row['parcel_address']}")
            candidates.append({
                "title": f"{county} County, Nebraska candidate {parcel}",
                "summary": "Nebraska Assessors Online owner-name result requiring owner-match review.",
                "source_artifact_index": 0,
                "jurisdiction": {"state": "NE", "county": county},
                "ownership": {"observed_names": [row["owner_name"]], "matches": matches},
                "identifiers": {
                    "parcel_number": parcel,
                    "account_number": None,
                    "schedule_number": None,
                    "source_record_identifier": parcel,
                },
                "property": {
                    "property_address": None,
                    "legal_description": row.get("legal_description") or None,
                },
                "classification": {"dryland_farm_status": "unknown", "rental_status": "unknown"},
                "open_questions": [
                    "Confirm owner identity before classification or publication selection.",
                    "Acquire parcel-detail acreage and land classification before atlas selection.",
                ],
                "review_notes": notes,
            })
        return candidates

    @staticmethod
    def _parcel(request: AcquisitionRequest) -> str:
        value = str(request.parameters.get("parcel_number") or request.parameters.get("parcel") or "").strip()
        if not value:
            raise ProviderError("Nebraska Assessors Online parcel search requires parcel_number or parcel")
        return value

    def search_parcel(self, request: AcquisitionRequest) -> AcquisitionResult:
        county = self._county(request)
        parcel = self._parcel(request)
        search_url = SEARCH_URL.format(county=county)
        metadata: dict[str, Any] = {
            "authority": f"{county} County Assessor via Nebraska Assessors Online",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": "parcel_number",
            "query_value": parcel,
            "state": "NE",
            "county": county,
            "parcel_number": parcel,
            "request_url": search_url,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": (
                "The county Data Sheet is parcel-enrichment evidence. Acreage observations are review leads until "
                "their label/context is reconciled to the canonical property record."
            ),
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = f"{self.name}/{request.job_id}"
            return AcquisitionResult(
                "completed",
                f"Would search Nebraska Assessors Online {county} County parcel={parcel} and archive its Data Sheet",
                metadata=metadata,
            )

        opener = self._opener_factory()
        get_final, get_body, get_status, _ = self._response(opener, Request(search_url))
        if get_status >= 400 or not get_body:
            raise ProviderError(f"Nebraska Assessors Online search form returned HTTP {get_status}", retryable=get_status >= 500)
        get_html = get_body.decode("utf-8", errors="replace")
        if not _looks_like_search_form(get_html):
            raise ProviderSchemaError("Nebraska Assessors Online search form no longer matches the expected property-search page")

        payload, diagnostics = discover_parcel_search(get_html)
        add_parcel_search_values(payload, diagnostics, parcel)
        action = diagnostics.get("form_action") or get_final
        post_url = urljoin(get_final, str(action))
        post_request = Request(
            post_url,
            data=urlencode(payload).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Referer": get_final},
            method="POST",
        )
        post_final, post_body, post_status, post_type = self._response(opener, post_request)
        if post_status >= 400 or not post_body:
            raise ProviderError(f"Nebraska Assessors Online parcel search returned HTTP {post_status}", retryable=post_status >= 500)
        post_html = post_body.decode("utf-8", errors="replace")
        if not _looks_like_results(post_html, post_final):
            raise ProviderSchemaError("Nebraska Assessors Online parcel-search response no longer matches the expected results page")
        rows = result_rows(post_html)
        if not rows:
            _require_zero_result(post_html)
        exact = [row for row in rows if str(row.get("parcel_number") or "").strip() == parcel]
        if len(exact) != 1:
            raise ProviderError(
                f"Nebraska Assessors Online parcel search expected one exact row for {parcel}; found {len(exact)}"
            )
        row = exact[0]
        href = row.get("detail_href")
        if not href:
            raise ProviderError(f"Nebraska Assessors Online parcel {parcel} result no longer exposes a detail link")

        search_artifact = self._archive(self._artifact_path(request, "parcel-search", post_body), post_body)
        detail_url = urljoin(post_final, str(href))
        detail_final, detail_body, detail_status, detail_type = self._response(
            opener, Request(detail_url, headers={"Referer": post_final})
        )
        if detail_status >= 400 or not detail_body:
            raise ProviderError(f"Nebraska Assessors Online parcel detail returned HTTP {detail_status}", retryable=detail_status >= 500)
        detail_html = detail_body.decode("utf-8", errors="replace")
        if parcel not in _page_text(detail_html):
            raise ProviderError(f"Nebraska Assessors Online parcel detail did not preserve requested parcel {parcel}")
        detail_artifact = self._archive(self._artifact_path(request, f"parcel-{parcel}-detail", detail_body), detail_body)

        sheet_payload, sheet_diag = discover_datasheet_submit(detail_html)
        add_datasheet_submit(sheet_payload, sheet_diag)
        sheet_action = sheet_diag.get("form_action") or detail_final
        sheet_url = urljoin(detail_final, str(sheet_action))
        sheet_request = Request(
            sheet_url,
            data=urlencode(sheet_payload).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Referer": detail_final},
            method="POST",
        )
        sheet_final, sheet_body, sheet_status, sheet_type = self._response(opener, sheet_request)
        if sheet_status >= 400 or not sheet_body:
            raise ProviderError(f"Nebraska Assessors Online Data Sheet returned HTTP {sheet_status}", retryable=sheet_status >= 500)
        lower_type = (sheet_type or "").casefold()
        suffix = "pdf" if "pdf" in lower_type or sheet_body.startswith(b"%PDF") else "html"
        sheet_artifact = self._archive(self._artifact_path(request, f"parcel-{parcel}-datasheet", sheet_body, suffix=suffix), sheet_body)

        acreage_observations: list[dict[str, Any]] = []
        if suffix == "html":
            acreage_observations = datasheet_acreage_observations(sheet_body.decode("utf-8", errors="replace"))
        metadata.update({
            "response_url": post_final,
            "http_status": post_status,
            "content_type": post_type or "text/html",
            "legal_description": row.get("legal_description") or None,
            "observed_owner_name": row.get("owner_name") or None,
            "detail_url": detail_final,
            "detail_content_type": detail_type or "text/html",
            "datasheet_url": sheet_final,
            "datasheet_content_type": sheet_type or ("application/pdf" if suffix == "pdf" else "text/html"),
            "datasheet_sha256": hashlib.sha256(sheet_body).hexdigest(),
            "datasheet_size_bytes": len(sheet_body),
            "datasheet_format": suffix,
            "acreage_observations": acreage_observations,
            "archive_versioning": "content-addressed",
            "form_controls": {
                "parcel_field": diagnostics.get("parcel_field"),
                "parcel_submit_field": (diagnostics.get("parcel_submit_control") or {}).get("name"),
                "datasheet_submit_field": (sheet_diag.get("datasheet_submit_control") or {}).get("name"),
            },
        })
        return AcquisitionResult(
            "completed",
            f"Archived Nebraska Assessors Online {county} County parcel {parcel} detail and Data Sheet",
            artifacts=[search_artifact, detail_artifact, sheet_artifact],
            metadata=metadata,
        )

    def search_property_owner(self, request: AcquisitionRequest) -> AcquisitionResult:
        county = self._county(request)
        surname = self._surname(request)
        _owner_configs(request)  # validate before network/dry-run
        search_url = SEARCH_URL.format(county=county)
        metadata: dict[str, Any] = {
            "authority": f"{county} County Assessor via Nebraska Assessors Online",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": "name_contains",
            "query_value": surname,
            "state": "NE",
            "county": county,
            "request_url": search_url,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": "Owner-name results are discovery evidence only; publication eligibility requires review.",
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = f"{self.name}/{request.job_id}"
            return AcquisitionResult(
                "completed",
                f"Would search Nebraska Assessors Online {county} County Name Contains={surname}",
                metadata=metadata,
            )

        opener = self._opener_factory()
        get_final, get_body, get_status, _ = self._response(opener, Request(search_url))
        if get_status >= 400 or not get_body:
            raise ProviderError(f"Nebraska Assessors Online search form returned HTTP {get_status}", retryable=get_status >= 500)
        get_html = get_body.decode("utf-8", errors="replace")
        if not _looks_like_search_form(get_html):
            raise ProviderSchemaError("Nebraska Assessors Online search form no longer matches the expected property-search page")

        payload, diagnostics = discover_name_search(get_html)
        add_search_values(payload, diagnostics, surname)
        action = diagnostics.get("form_action") or get_final
        post_url = urljoin(get_final, str(action))
        post_request = Request(
            post_url,
            data=urlencode(payload).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Referer": get_final},
            method="POST",
        )
        post_final, post_body, post_status, post_type = self._response(opener, post_request)
        if post_status >= 400 or not post_body:
            raise ProviderError(f"Nebraska Assessors Online owner search returned HTTP {post_status}", retryable=post_status >= 500)
        post_html = post_body.decode("utf-8", errors="replace")
        if not _looks_like_results(post_html, post_final):
            raise ProviderSchemaError("Nebraska Assessors Online owner-search response no longer matches the expected results page")

        result_artifact = self._archive(self._artifact_path(request, "owner-search", post_body), post_body)
        rows = result_rows(post_html)
        if not rows:
            _require_zero_result(post_html)
        candidates = self._candidates(request, rows)
        artifacts: list[Path] = [result_artifact]
        detail_parcels: list[str] = []
        detail_failures: list[dict[str, str]] = []

        for row in rows:
            href = row.get("detail_href")
            parcel = str(row.get("parcel_number") or "").strip()
            if not href or not parcel:
                continue
            detail_url = urljoin(post_final, str(href))
            try:
                _, detail_body, detail_status, _ = self._response(
                    opener,
                    Request(detail_url, headers={"Referer": post_final}),
                )
                if detail_status >= 400 or not detail_body:
                    raise ProviderError(f"detail HTTP {detail_status}", retryable=detail_status >= 500)
                detail_path = self._artifact_path(request, f"parcel-{parcel}-detail", detail_body)
                artifacts.append(self._archive(detail_path, detail_body))
                detail_parcels.append(parcel)
            except ProviderError as exc:
                detail_failures.append({"parcel_number": parcel, "error": str(exc)})

        metadata.update({
            "response_url": post_final,
            "http_status": post_status,
            "content_type": post_type or "text/html",
            "response_sha256": hashlib.sha256(post_body).hexdigest(),
            "response_size_bytes": len(post_body),
            "archive_versioning": "content-addressed",
            "search_result_row_count": len(rows),
            "search_result_classification": "matches" if rows else "zero_result",
            "property_candidate_count": len(candidates),
            "owner_result_parcels": sorted({str((c.get("identifiers") or {}).get("parcel_number")) for c in candidates}),
            "detail_page_count": len(detail_parcels),
            "detail_parcels": sorted(detail_parcels),
            "detail_failures": detail_failures,
            "form_controls": {
                "name_field": diagnostics.get("name_field"),
                "submit_field": (diagnostics.get("name_submit_control") or {}).get("name"),
            },
        })
        status = "partial" if detail_failures else "completed"
        message = (
            f"Archived Nebraska Assessors Online {county} County owner search for Name Contains={surname}; "
            f"{len(candidates)} candidate(s), {len(detail_parcels)} detail page(s)"
        )
        return AcquisitionResult(
            status,
            message,
            artifacts=artifacts,
            metadata=metadata,
            property_candidates=candidates,
        )
