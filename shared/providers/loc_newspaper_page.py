"""One known newspaper page from the Library of Congress. Offline fixtures only (#11).

Not registered, so the acquisition queue cannot select it, and it refuses any
transport that could reach another machine. It fetches an issue record, then one
page image and that page's OCR, and stores each response exactly as received.

Read from public documentation on 2027-01-01 (loc.gov/apis, loc.gov/legal):
the issue address, `segments` as the pages of an issue, `access_restricted`, the
text-service address and formats, the image host, and the request limits.

ASSUMED, because the documentation does not say, and to be checked against one
real response before any live use:
  * page N is the Nth segment;
  * a segment lists its image under `files`, as the resource object does, and
    names its text under `fulltext_service` or `word_coordinates`;
  * the text service returns ALTO as XML rather than wrapped in JSON.
Anything that does not fit is refused rather than guessed at.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request
import xml.etree.ElementTree as ElementTree

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .bounded_http import BoundedTransport, TransportLimits

CATALOG, FILES = "www.loc.gov", "tile.loc.gov"
TEXT_PATH = "/text-services/word-coordinates-service"
# The legal page asks for 10 requests a minute; the API page allows 20. Use the stricter.
MIN_INTERVAL_SECONDS = 6.0
LIMITS = TransportLimits(
    allowed_hosts=frozenset({CATALOG, FILES}), max_requests=5, max_bytes=60 * 1024 * 1024,
    max_seconds=180.0, min_interval_seconds=MIN_INTERVAL_SECONDS, max_redirects=1)
USER_AGENT = "BookWorks (newspaper page acquisition)"
# media type -> (file extension, how the file must begin), best first
IMAGES = {
    "image/jp2": ("jp2", b"\x00\x00\x00\x0cjP  \r\n\x87\n"),
    "image/tiff": ("tif", (b"II*\x00", b"MM\x00*")),
    "image/jpeg": ("jpg", b"\xff\xd8\xff"),
}
RIGHTS_FIELDS = ("rights", "rights_advisory", "rights_information")


def _texts(value: Any, name: str) -> list[str]:
    """A field documented as text or a list of text."""
    items = value if isinstance(value, list) else [] if value is None else [value]
    if any(not isinstance(item, str) for item in items):
        raise ProviderSchemaError(f"item field '{name}' is not text")
    return [item.strip() for item in items if item.strip()]


def _sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class LocNewspaperPageProvider(AcquisitionProvider):
    name = "loc-newspaper-page"
    version = "1"
    supported_operations = ("download_document",)

    def __init__(self, transport: BoundedTransport | None = None) -> None:
        if transport is not None:
            if type(transport) is not BoundedTransport or not transport.loopback_only:
                raise ProviderError("Library of Congress acquisition is disabled; only offline fixtures are allowed")
            if not transport.limits.allowed_hosts <= LIMITS.allowed_hosts:
                raise ProviderError("the transport allows hosts this provider does not use")
            if transport.limits.min_interval_seconds < MIN_INTERVAL_SECONDS:
                raise ProviderError(f"requests must be at least {MIN_INTERVAL_SECONDS:g} seconds apart")
        self._transport = transport

    # -------------------------------------------------------------- request

    @staticmethod
    def _identity(parameters: dict[str, Any]) -> dict[str, Any]:
        unknown = sorted(set(parameters) - {"lccn", "issue_date", "edition", "page", "allow_unstated_rights"})
        if unknown:
            raise ProviderError(f"unknown parameter: {', '.join(unknown)}")
        lccn = parameters.get("lccn")
        if not isinstance(lccn, str) or not re.fullmatch(r"[a-z]{0,3}\d{8,10}", lccn):
            raise ProviderError("lccn must be a Library of Congress control number such as sn00000000")
        try:
            issued = date.fromisoformat(str(parameters.get("issue_date"))).isoformat()
        except ValueError:
            raise ProviderError("issue_date must be YYYY-MM-DD") from None
        numbers = {"edition": parameters.get("edition", 1), "page": parameters.get("page")}
        for name, value in numbers.items():
            if type(value) is not int or not 1 <= value <= 999:
                raise ProviderError(f"{name} must be a whole number from 1 to 999")
        if type(parameters.get("allow_unstated_rights", False)) is not bool:
            raise ProviderError("allow_unstated_rights must be true or false")
        return {"lccn": lccn, "issue_date": issued, **numbers}

    def _fetch(self, url: str, accept: dict[str, Any], what: str) -> tuple[bytes, dict[str, Any]]:
        """One response, refused unless it is the kind of file that was asked for."""
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": ", ".join(accept)})
        try:
            with self._transport.open(request) as response:
                body, final = response.read(), response.geturl()
                kind = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        except HTTPError as exc:
            exc.close()
            if exc.code == 404:
                raise ProviderError(f"{what} was not found") from exc
            if exc.code == 429:
                raise ProviderError("the Library of Congress rate limit was reached; wait at least an hour") from exc
            raise ProviderError(f"{what} returned HTTP {exc.code}", retryable=exc.code >= 500) from exc
        except (URLError, OSError) as exc:
            raise ProviderError(f"could not fetch {what}: {exc}", retryable=True) from exc
        if kind == "text/html":
            raise ProviderError(f"{what} returned a web page, possibly a CAPTCHA; stop and check in a browser")
        if kind not in accept:
            raise ProviderSchemaError(f"{what} has unexpected type {kind or 'none'!r}")
        if not body:
            raise ProviderSchemaError(f"{what} is empty")
        return body, {"request_url": url, "response_url": final, "media_type": kind,
                      "sha256": _sha256(body), "size_bytes": len(body)}

    # ------------------------------------------------------------- response

    @staticmethod
    def _issue(body: bytes, wanted: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """The item and the requested page, if the record is for the requested issue."""
        try:
            issue = json.loads(body)
        except ValueError as exc:
            raise ProviderSchemaError("issue record is not JSON") from exc
        item = issue.get("item") if isinstance(issue, dict) else None
        segments = issue.get("segments") if isinstance(issue, dict) else None
        if not isinstance(item, dict) or not isinstance(segments, list) or not segments:
            raise ProviderSchemaError("issue record has no item or no segments")
        if wanted["lccn"] not in _texts(item.get("number_lccn"), "number_lccn"):
            raise ProviderSchemaError("issue record is for a different newspaper, or does not name its LCCN")
        dates = _texts(item.get("date_issued"), "date_issued") or _texts(item.get("date"), "date")
        if dates != [wanted["issue_date"]]:
            raise ProviderSchemaError("issue record is for a different date, or does not state one")
        editions = _texts(item.get("number_edition"), "number_edition")
        if editions and str(wanted["edition"]) not in editions:
            raise ProviderSchemaError("issue record is for a different edition")
        if wanted["page"] > len(segments):
            raise ProviderError(f"page {wanted['page']} does not exist: the issue has {len(segments)} page(s)")
        segment = segments[wanted["page"] - 1]
        if not isinstance(segment, dict):
            raise ProviderSchemaError("page entry is not an object")
        return item, segment

    @staticmethod
    def _rights(item: dict[str, Any], allow_unstated: bool) -> dict[str, Any]:
        """What the Library says, without drawing a conclusion from it."""
        if item.get("access_restricted") is not False:
            raise ProviderError("access is restricted, or the record does not say; not acquired")
        stated = {name: texts for name in RIGHTS_FIELDS if (texts := _texts(item.get(name), name))}
        if not stated and not allow_unstated:
            raise ProviderError("the record states no rights; review it, then set allow_unstated_rights to continue")
        return {"stated": stated, "access_restricted": False, "redistribution_allowed": None,
                "note": "The Library generally does not own these rights. Determine copyright before publishing."}

    @staticmethod
    def _file_url(value: Any, what: str) -> str:
        parts = urlsplit(value) if isinstance(value, str) else None
        if not parts or parts.scheme != "https" or parts.netloc != FILES or parts.fragment:
            raise ProviderSchemaError(f"{what} is not an https address on {FILES}")
        return value

    def _image(self, segment: dict[str, Any]) -> tuple[str, str]:
        files: list[Any] = []
        for entry in segment.get("files") if isinstance(segment.get("files"), list) else []:
            files.extend(entry if isinstance(entry, list) else [entry])
        for kind in IMAGES:
            urls = {entry.get("url") for entry in files if isinstance(entry, dict) and entry.get("mimetype") == kind}
            if len(urls) > 1:
                raise ProviderSchemaError(f"page lists more than one {kind} file")
            if urls:
                return self._file_url(urls.pop(), "page image"), kind
        raise ProviderSchemaError("page lists no image in a supported format")

    def _text_url(self, segment: dict[str, Any]) -> str | None:
        """The page's text as ALTO, whichever format the record links to."""
        value = segment.get("fulltext_service") or segment.get("word_coordinates")
        if not value:
            return None
        parts = urlsplit(self._file_url(value, "page text"))
        names = parse_qs(parts.query).get("segment", [])
        if parts.path != TEXT_PATH or len(names) != 1:
            raise ProviderSchemaError("page text is not a text-service address for one page")
        return f"https://{FILES}{TEXT_PATH}?" + urlencode({"segment": names[0], "format": "alto_xml"})

    @staticmethod
    def _ocr(body: bytes, image_sha256: str) -> dict[str, Any]:
        """What the ALTO file says about how it was made. Its text is left alone."""
        try:
            if re.search("<!(DOCTYPE|ENTITY)", body.decode("utf-8-sig")):
                raise ProviderSchemaError("page text declares a document type")
            root = ElementTree.fromstring(body)
        except (ElementTree.ParseError, ValueError, LookupError) as exc:
            raise ProviderSchemaError("page text is not XML") from exc

        def found(name: str) -> list[ElementTree.Element]:
            return [node for node in root.iter() if isinstance(node.tag, str) and node.tag.rpartition("}")[2] == name]

        if root.tag.rpartition("}")[2] != "alto" or len(found("Page")) != 1:
            raise ProviderSchemaError("page text is not ALTO for one page")
        engines = [
            {"name": name, "version": version}
            for node in found("processingSoftware")
            for values in [{child.tag.rpartition("}")[2]: (child.text or "").strip() for child in node}]
            for name, version in [(values.get("softwareName") or None, values.get("softwareVersion") or None)]
            if name]
        return {"kind": "machine reading, not corrected", "format": "ALTO XML", "produced_by": "archive",
                "software": engines, "software_stated": bool(engines), "word_count": len(found("String")),
                "page_image_sha256": image_sha256,
                "note": "Stored beside this image. The archive does not state which image file the text was read from."}

    # ------------------------------------------------------------ operation

    def download_document(self, request: AcquisitionRequest) -> AcquisitionResult:
        wanted = self._identity(request.parameters)
        issue_url = (f"https://{CATALOG}/resource/{wanted['lccn']}/{wanted['issue_date']}"
                     f"/ed-{wanted['edition']}/?fo=json")
        label = f"{wanted['lccn']} {wanted['issue_date']} ed-{wanted['edition']} page {wanted['page']}"
        metadata: dict[str, Any] = {
            "authority": "Library of Congress", "provider": self.name, "provider_version": self.version,
            "identifiers": wanted, "request_url": issue_url}
        if request.dry_run:
            return AcquisitionResult("completed", f"Would acquire {label}", metadata=metadata)
        if self._transport is None:
            raise ProviderError("Library of Congress acquisition is disabled; only offline fixtures are allowed")

        issue_body, issue_source = self._fetch(issue_url, {"application/json": None}, "issue record")
        item, segment = self._issue(issue_body, wanted)
        rights = self._rights(item, request.parameters.get("allow_unstated_rights", False))
        image_url, image_kind = self._image(segment)
        text_url = self._text_url(segment)
        image_body, image_source = self._fetch(image_url, {image_kind: None}, "page image")
        extension, beginning = IMAGES[image_kind]
        if not image_body.startswith(beginning):
            raise ProviderSchemaError(f"page image is not really {image_kind}")
        text_body, text_source, ocr = None, None, None
        if text_url:
            text_body, text_source = self._fetch(text_url, {"text/xml": None, "application/xml": None}, "page text")
            ocr = self._ocr(text_body, image_source["sha256"])

        # Everything is checked; only now is anything written.
        stem = f"page-{wanted['page']}"
        kept = [(f"issue-{issue_source['sha256'][:12]}.json", issue_body),
                (f"{stem}-{image_source['sha256'][:12]}.{extension}", image_body)]
        if text_body is not None:
            kept.append((f"{stem}-ocr-{text_source['sha256'][:12]}.xml", text_body))
        record = {
            "record_type": "loc_newspaper_page_acquisition", "version": 1,
            "identifiers": {"archive": "Library of Congress", **wanted},
            "page_selection": f"segment {wanted['page']} in the issue record's order; the printed number may differ",
            "title": _texts(item.get("title"), "title"),
            "rights": rights,
            "evidence": {"issue_record": {"file": kept[0][0], **issue_source},
                         "page_image": {"file": kept[1][0], **image_source}},
            "ocr": {"file": kept[2][0], **text_source, **ocr} if ocr else None,
            "interpretation": None,
        }
        body = (json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        folder = request.archive_root / self.name / request.job_id
        comparison = self._compare(folder, record)
        artifacts = [self._store(folder / name, content)
                     for name, content in [*kept, (f"{stem}-record-{_sha256(body)[:12]}.json", body)]]
        metadata.update(
            retrieved_at=datetime.now(timezone.utc).isoformat(), rights=rights, comparison=comparison,
            response_sha256={"issue_record": issue_source["sha256"], "page_image": image_source["sha256"],
                             "ocr": text_source["sha256"] if text_source else None},
            verification_note="Archived as received. Reading and interpreting the page remain separate steps.")
        return AcquisitionResult(
            "completed" if ocr else "partial",
            f"Archived {label}" + ("" if ocr else " without OCR: the archive lists none"), artifacts, metadata)

    @staticmethod
    def _store(path: Path, body: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as handle:
                handle.write(body)
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != body:
                raise ProviderError(f"Refusing to overwrite changed acquisition artifact: {path.name}") from None
        return path

    @staticmethod
    def _compare(folder: Path, record: dict[str, Any]) -> dict[str, Any]:
        """Compare with earlier copies of this page. The issue record changes on its own, so it is only noted."""
        def hashes(entry: dict[str, Any]) -> dict[str, str | None]:
            return {"page_image": entry["evidence"]["page_image"]["sha256"],
                    "ocr": (entry["ocr"] or {}).get("sha256"), "rights": entry["rights"]["stated"]}

        earlier = []
        for path in sorted(folder.glob(f"page-{record['identifiers']['page']}-record-*.json")):
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
                if previous["identifiers"] != record["identifiers"]:
                    raise ProviderError(f"{path.name} in this job is for a different page")
                earlier.append((path.name, hashes(previous)))
            except (ValueError, KeyError, TypeError) as exc:
                raise ProviderError(f"earlier record {path.name} is unreadable") from exc
        now = hashes(record)
        if not earlier:
            return {"status": "first", "changed": [], "compared_with": []}
        same = [name for name, values in earlier if values == now]
        if same:
            return {"status": "repeated", "changed": [], "compared_with": same}
        changed = sorted({key for _, values in earlier for key in now if values[key] != now[key]})
        return {"status": "changed", "changed": changed, "compared_with": [name for name, _ in earlier]}
