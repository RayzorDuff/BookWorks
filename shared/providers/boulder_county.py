#!/usr/bin/env python3
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    from shared.property_discovery import normalize_owner_name, owner_match_basis
    from shared.scripts.asset_workspaces import asset_uri, load_asset_roots
except ImportError:  # acquisition_queue.py imports providers with shared/ on sys.path
    from property_discovery import normalize_owner_name, owner_match_basis  # type: ignore
    from scripts.asset_workspaces import asset_uri, load_asset_roots  # type: ignore

from .base import AcquisitionProvider, AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError


OWNER_ADDRESS_URL = "https://assessor.boco.solutions/ASR_PublicDataFiles/Owner_Address.csv"
BUILDINGS_URL = "https://assessor.boco.solutions/ASR_PublicDataFiles/Buildings.csv"
USER_AGENT = "BookWorks/3.4"
REQUIRED_FIELDS = {"CreatedDate", "strap", "folio", "owner_name"}
BULK_DATA_WORKSPACE = "property-public-data"
FILTERED_FIELDS = (
    "CreatedDate", "strap", "folio", "owner_name",
    "str_num", "str_pfx", "str", "str_sfx", "str_unit", "city",
    "sub_dscr", "legalDscr", "account_type",
)


def _clean(value: Any) -> str | None:
    text = " ".join(str(value or "").split()).strip()
    return text or None


def _property_address(row: dict[str, str]) -> str | None:
    street_parts = [
        _clean(row.get("str_num")),
        _clean(row.get("str_pfx")),
        _clean(row.get("str")),
        _clean(row.get("str_sfx")),
        _clean(row.get("str_unit")),
    ]
    street = " ".join(part for part in street_parts if part)
    city = _clean(row.get("city"))
    if street and city:
        return f"{street}, {city} CO"
    return street or city


def _review_notes(row: dict[str, str]) -> list[str]:
    notes: list[str] = []
    subdivision = _clean(row.get("sub_dscr"))
    legal = _clean(row.get("legalDscr"))
    account_type = _clean(row.get("account_type"))
    if subdivision:
        notes.append(f"County assessor subdivision: {subdivision}")
    if legal:
        notes.append(f"County assessor abbreviated legal description: {legal}")
    if account_type:
        notes.append(f"County assessor account type: {account_type}")
    return notes


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class BoulderCountyProvider(AcquisitionProvider):
    """Discover Boulder County candidates from the official nightly Assessor dataset.

    Boulder County publishes Owner_Address.csv as an official nightly export. The
    county-wide snapshot is intentionally stored outside Git in the configured
    ``property-public-data`` BookWorks asset workspace. BookWorks commits only a
    small owner-specific filtered result plus portable provenance pointing to the
    external snapshot. Owner mailing-address fields are never copied into tracked
    candidate or filtered-result records.
    """

    name = "boulder-county"
    version = "2"
    supported_operations = ("search_property_owner", "search_building_details")

    def __init__(
        self,
        opener: Callable[..., Any] | None = None,
        *,
        asset_roots: dict[str, Path] | None = None,
    ) -> None:
        self._opener = opener or urlopen
        self._asset_roots = asset_roots

    @staticmethod
    def _validate_jurisdiction(request: AcquisitionRequest) -> None:
        state = str(request.parameters.get("state") or "CO").strip().upper()
        county = str(request.parameters.get("county") or "Boulder").strip().casefold()
        if state != "CO" or county not in {"boulder", "boulder county"}:
            raise ProviderError("Boulder County owner discovery requires state=CO and county=Boulder")

    @staticmethod
    def _owner_context(request: AcquisitionRequest) -> tuple[str, str, str, list[str]]:
        canonical = str(request.parameters.get("canonical_owner_name") or request.parameters.get("owner_name") or "").strip()
        if not canonical:
            raise ProviderError("Boulder County owner discovery requires canonical_owner_name or owner_name")
        owner_definition_id = str(request.parameters.get("owner_definition_id") or "unspecified-owner-definition").strip()
        owner_id = str(request.parameters.get("owner_id") or "unspecified-owner").strip()
        variants_raw = request.parameters.get("search_variants")
        if variants_raw is None:
            variants = [str(request.parameters.get("owner_name") or canonical).strip()]
        elif isinstance(variants_raw, list):
            variants = [str(value).strip() for value in variants_raw if str(value).strip()]
        else:
            raise ProviderError("Boulder County search_variants must be a list when supplied")
        if not variants:
            raise ProviderError("Boulder County owner discovery requires at least one search variant")
        return canonical, owner_definition_id, owner_id, variants

    def _workspace_root(self) -> Path:
        roots = self._asset_roots if self._asset_roots is not None else load_asset_roots()
        root = roots.get(BULK_DATA_WORKSPACE)
        if root is None:
            raise ProviderError(
                "Boulder County bulk acquisition requires asset_roots.property-public-data "
                "in .bookworks.local.yml so the county-wide dataset remains outside Git"
            )
        root.mkdir(parents=True, exist_ok=True)
        return root

    @staticmethod
    def _dataset_relative_directory() -> Path:
        day = datetime.now(timezone.utc).date().isoformat()
        return Path("boulder-county") / "datasets" / day

    def _dataset_directory(self) -> Path:
        return self._workspace_root() / self._dataset_relative_directory()

    def _cached_dataset(self) -> Path | None:
        cache_dir = self._dataset_directory()
        matches = sorted(cache_dir.glob("owner-address-*.csv")) if cache_dir.exists() else []
        return matches[-1] if matches else None

    def _dataset_uri(self, path: Path) -> str:
        relative = self._dataset_relative_directory() / path.name
        return asset_uri(BULK_DATA_WORKSPACE, relative.as_posix())

    def _download_dataset(self) -> tuple[Path, str, str, bool]:
        cached = self._cached_dataset()
        if cached is not None:
            digest = _sha256_file(cached)
            expected_suffix = digest[:12]
            if expected_suffix not in cached.stem:
                raise ProviderError(
                    "Cached Boulder County dataset filename/checksum mismatch; "
                    "remove the cached file and reacquire"
                )
            return cached, self._dataset_uri(cached), digest, True

        cache_dir = self._dataset_directory()
        cache_dir.mkdir(parents=True, exist_ok=True)
        temp = cache_dir / ".owner-address-download.tmp"
        http_request = Request(OWNER_ADDRESS_URL, headers={"User-Agent": USER_AGENT, "Accept": "text/csv,*/*"})
        digest = hashlib.sha256()
        try:
            response = self._opener(http_request, timeout=90)
            try:
                status = getattr(response, "status", 200)
                if status != 200:
                    raise ProviderError(f"Boulder County owner dataset returned HTTP {status}", retryable=status >= 500)
                with temp.open("wb") as fh:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                        fh.write(chunk)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            temp.unlink(missing_ok=True)
            retryable = exc.code >= 500 or exc.code in {408, 429}
            raise ProviderError(f"Boulder County owner dataset returned HTTP {exc.code}", retryable=retryable) from exc
        except (URLError, TimeoutError, OSError) as exc:
            temp.unlink(missing_ok=True)
            raise ProviderError(f"Could not retrieve Boulder County owner dataset: {exc}", retryable=True) from exc

        if not temp.exists() or temp.stat().st_size == 0:
            temp.unlink(missing_ok=True)
            raise ProviderError("Boulder County owner dataset download was empty")
        digest_hex = digest.hexdigest()
        target = cache_dir / f"owner-address-{digest_hex[:12]}.csv"
        temp.replace(target)
        return target, self._dataset_uri(target), digest_hex, False

    @staticmethod
    def _matching_rows(path: Path, variants: list[str]) -> tuple[list[dict[str, str]], str | None]:
        rows: list[dict[str, str]] = []
        created_date: str | None = None
        variant_tokens = [
            (variant, {token for token in normalize_owner_name(variant).split() if len(token) > 1})
            for variant in variants
        ]
        named_rows = 0
        with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh)
            fields = set(reader.fieldnames or [])
            missing = sorted(REQUIRED_FIELDS - fields)
            if missing:
                raise ProviderSchemaError(f"Boulder County owner dataset is missing expected field(s): {', '.join(missing)}")
            for row in reader:
                if created_date is None:
                    created_date = _clean(row.get("CreatedDate"))
                observed = _clean(row.get("owner_name"))
                if not observed:
                    continue
                named_rows += 1
                observed_tokens = set(normalize_owner_name(observed).split())
                plausible = [
                    variant
                    for variant, required_tokens in variant_tokens
                    if required_tokens and required_tokens.issubset(observed_tokens)
                ]
                if not plausible:
                    continue
                matches = [(variant, owner_match_basis(observed, variant)) for variant in plausible]
                matches = [(variant, basis) for variant, basis in matches if basis is not None]
                if matches:
                    copy = dict(row)
                    copy["__matches__"] = matches  # type: ignore[assignment]
                    rows.append(copy)
        # The county-wide export always has owners; none means it is truncated or reshaped.
        if not named_rows:
            raise ProviderSchemaError("Boulder County owner dataset has no rows with an owner_name")
        return rows, created_date

    @staticmethod
    def _filtered_rows(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for row in rows:
            filtered = {field: _clean(row.get(field)) for field in FILTERED_FIELDS}
            filtered["matches"] = [
                {"search_variant": variant, "match_basis": basis}
                for variant, basis in (row.get("__matches__") or [])  # type: ignore[misc]
            ]
            result.append(filtered)
        return result

    @staticmethod
    def _write_filtered_result(
        request: AcquisitionRequest,
        *,
        canonical: str,
        variants: list[str],
        dataset_uri: str,
        dataset_sha256: str,
        dataset_size_bytes: int,
        dataset_created_date: str | None,
        rows: list[dict[str, str]],
    ) -> Path:
        payload = {
            "provider": "boulder-county",
            "authority": "Boulder County Assessor",
            "operation": "search_property_owner",
            "canonical_owner_name": canonical,
            "search_variants": variants,
            "bulk_dataset": {
                "uri": dataset_uri,
                "sha256": dataset_sha256,
                "size_bytes": dataset_size_bytes,
                "created_date": dataset_created_date,
                "source_url": OWNER_ADDRESS_URL,
            },
            "matching_owner_row_count": len(rows),
            "rows": BoulderCountyProvider._filtered_rows(rows),
            "privacy_note": "Owner mailing-address fields are intentionally omitted.",
        }
        encoded = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        directory = request.archive_root / "boulder-county" / request.job_id
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"owner-search-{digest[:12]}.json"
        if target.exists() and target.read_bytes() != encoded:
            raise ProviderError(f"Refusing to overwrite differing Boulder owner-search result: {target}")
        target.write_bytes(encoded)
        return target

    @staticmethod
    def _property_candidates(
        request: AcquisitionRequest,
        rows: list[dict[str, str]],
        canonical: str,
        owner_definition_id: str,
        owner_id: str,
    ) -> list[dict[str, Any]]:
        aggregated: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            parcel = _clean(row.get("folio"))
            account = _clean(row.get("strap"))
            if not parcel and not account:
                raise ProviderError("Boulder County owner row lacks both parcel and account identifiers")
            key = (parcel or "", account or "")
            observed = _clean(row.get("owner_name"))
            raw_matches = row.get("__matches__") or []  # type: ignore[assignment]
            matches = [
                {
                    "owner_definition_id": owner_definition_id,
                    "owner_id": owner_id,
                    "canonical_name": canonical,
                    "search_variant": variant,
                    "match_basis": basis,
                }
                for variant, basis in raw_matches  # type: ignore[misc]
            ]
            candidate = aggregated.get(key)
            if candidate is None:
                candidate = {
                    "title": f"Boulder County candidate {parcel or account}",
                    "summary": "Boulder County Assessor owner-dataset result requiring owner-match review.",
                    "source_artifact_index": 0,
                    "jurisdiction": {"state": "CO", "county": "Boulder"},
                    "ownership": {"observed_names": [], "matches": []},
                    "identifiers": {
                        "parcel_number": parcel,
                        "account_number": account,
                        "schedule_number": None,
                        "source_record_identifier": account or parcel,
                    },
                    "property": {
                        "property_address": _property_address(row),
                        "property_class": _clean(row.get("account_type")),
                        "property_use": None,
                        "acreage": None,
                        "improvement_type": None,
                        "year_built": None,
                        "assessor_value": None,
                    },
                    "classification": {"dryland_farm_status": "unknown", "rental_status": "unknown"},
                    "open_questions": ["Confirm owner identity before classification or publication selection."],
                    "review_notes": _review_notes(row),
                }
                aggregated[key] = candidate
            if observed and observed not in candidate["ownership"]["observed_names"]:
                candidate["ownership"]["observed_names"].append(observed)
            for match in matches:
                if match not in candidate["ownership"]["matches"]:
                    candidate["ownership"]["matches"].append(match)
            for note in _review_notes(row):
                if note not in candidate["review_notes"]:
                    candidate["review_notes"].append(note)
        return list(aggregated.values())

    def _cached_buildings_dataset(self) -> Path | None:
        cache_dir = self._dataset_directory()
        matches = sorted(cache_dir.glob("buildings-*.csv")) if cache_dir.exists() else []
        return matches[-1] if matches else None

    def _download_buildings_dataset(self) -> tuple[Path, str, str, bool]:
        cached = self._cached_buildings_dataset()
        if cached is not None:
            digest = _sha256_file(cached)
            if digest[:12] not in cached.stem:
                raise ProviderError(
                    "Cached Boulder County Buildings dataset filename/checksum mismatch; remove the cached file and reacquire"
                )
            return cached, self._dataset_uri(cached), digest, True

        cache_dir = self._dataset_directory()
        cache_dir.mkdir(parents=True, exist_ok=True)
        temp = cache_dir / ".buildings-download.tmp"
        http_request = Request(BUILDINGS_URL, headers={"User-Agent": USER_AGENT, "Accept": "text/csv,*/*"})
        digest = hashlib.sha256()
        try:
            response = self._opener(http_request, timeout=90)
            try:
                status = getattr(response, "status", 200)
                if status != 200:
                    raise ProviderError(f"Boulder County Buildings dataset returned HTTP {status}", retryable=status >= 500)
                with temp.open("wb") as fh:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                        fh.write(chunk)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            temp.unlink(missing_ok=True)
            retryable = exc.code >= 500 or exc.code in {408, 429}
            raise ProviderError(f"Boulder County Buildings dataset returned HTTP {exc.code}", retryable=retryable) from exc
        except (URLError, TimeoutError, OSError) as exc:
            temp.unlink(missing_ok=True)
            raise ProviderError(f"Could not retrieve Boulder County Buildings dataset: {exc}", retryable=True) from exc

        if not temp.exists() or temp.stat().st_size == 0:
            temp.unlink(missing_ok=True)
            raise ProviderError("Boulder County Buildings dataset download was empty")
        digest_hex = digest.hexdigest()
        target = cache_dir / f"buildings-{digest_hex[:12]}.csv"
        temp.replace(target)
        return target, self._dataset_uri(target), digest_hex, False

    @staticmethod
    def _building_accounts(request: AcquisitionRequest) -> list[str]:
        raw = request.parameters.get("account_numbers")
        if isinstance(raw, list):
            accounts = [str(value).strip().upper() for value in raw if str(value).strip()]
        else:
            one = str(request.parameters.get("account_number") or "").strip().upper()
            accounts = [one] if one else []
        if not accounts:
            raise ProviderError("Boulder County building-detail search requires account_number or account_numbers")
        return list(dict.fromkeys(accounts))

    @staticmethod
    def _matching_building_rows(path: Path, accounts: list[str]) -> tuple[list[dict[str, str]], str | None]:
        targets = {value.upper() for value in accounts}
        account_rows = 0
        rows: list[dict[str, str]] = []
        created_date: str | None = None
        with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh)
            fields = set(reader.fieldnames or [])
            if "strap" not in fields:
                raise ProviderSchemaError("Boulder County Buildings dataset is missing expected field: strap")
            for row in reader:
                if created_date is None:
                    created_date = _clean(row.get("CreatedDate"))
                account = str(row.get("strap") or "").strip().upper()
                account_rows += bool(account)
                if account in targets:
                    rows.append({str(k): _clean(v) for k, v in row.items()})
        if not account_rows:
            raise ProviderSchemaError("Boulder County Buildings dataset has no rows with an account (strap)")
        return rows, created_date

    @staticmethod
    def _write_building_result(
        request: AcquisitionRequest,
        *,
        accounts: list[str],
        dataset_uri: str,
        dataset_sha256: str,
        dataset_size_bytes: int,
        dataset_created_date: str | None,
        rows: list[dict[str, str]],
    ) -> Path:
        payload = {
            "provider": "boulder-county",
            "authority": "Boulder County Assessor",
            "operation": "search_building_details",
            "account_numbers": accounts,
            "bulk_dataset": {
                "uri": dataset_uri,
                "sha256": dataset_sha256,
                "size_bytes": dataset_size_bytes,
                "created_date": dataset_created_date,
                "source_url": BUILDINGS_URL,
            },
            "matching_building_row_count": len(rows),
            "rows": rows,
            "review_note": "Rows are filtered by assessor account (strap); factual normalization remains a separate review step.",
        }
        encoded = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        directory = request.archive_root / "boulder-county" / request.job_id
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"building-details-{digest[:12]}.json"
        if target.exists() and target.read_bytes() != encoded:
            raise ProviderError(f"Refusing to overwrite differing Boulder building-detail result: {target}")
        target.write_bytes(encoded)
        return target

    def search_building_details(self, request: AcquisitionRequest) -> AcquisitionResult:
        self._validate_jurisdiction(request)
        accounts = self._building_accounts(request)
        metadata = {
            "authority": "Boulder County Assessor",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": "nightly_buildings_dataset_local_filter",
            "account_numbers": accounts,
            "dataset_url": BUILDINGS_URL,
            "dataset_workspace": BULK_DATA_WORKSPACE,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": "Acquisition filters the official Buildings.csv dataset; factual normalization remains separate.",
        }
        if request.dry_run:
            metadata["planned_bulk_asset_directory"] = (
                f"bwasset://{BULK_DATA_WORKSPACE}/{self._dataset_relative_directory().as_posix()}"
            )
            return AcquisitionResult(
                "completed",
                f"Would filter Boulder County nightly Buildings dataset for {len(accounts)} account(s)",
                metadata=metadata,
            )

        dataset, dataset_uri, dataset_sha256, cache_reused = self._download_buildings_dataset()
        rows, created_date = self._matching_building_rows(dataset, accounts)
        filtered = self._write_building_result(
            request,
            accounts=accounts,
            dataset_uri=dataset_uri,
            dataset_sha256=dataset_sha256,
            dataset_size_bytes=dataset.stat().st_size,
            dataset_created_date=created_date,
            rows=rows,
        )
        metadata.update({
            "cache_reused": cache_reused,
            "dataset_asset_uri": dataset_uri,
            "dataset_sha256": dataset_sha256,
            "dataset_size_bytes": dataset.stat().st_size,
            "dataset_created_date": created_date,
            "matching_building_row_count": len(rows),
            "matched_accounts": sorted({str(row.get("strap") or "").upper() for row in rows if row.get("strap")}),
        })
        return AcquisitionResult(
            "completed",
            f"Archived Boulder County building-detail rows for {len(accounts)} account(s)",
            artifacts=[filtered],
            external_artifacts=[{
                "uri": dataset_uri,
                "original_filename": dataset.name,
                "media_type": "text/csv",
                "format": "csv",
                "size_bytes": dataset.stat().st_size,
                "sha256": dataset_sha256,
                "title": f"Boulder County Assessor Buildings.csv snapshot {datetime.now(timezone.utc).date().isoformat()}",
                "summary": "Official Boulder County Assessor bulk building dataset retained outside Git and filtered to in-scope structure accounts.",
            }],
            metadata=metadata,
        )

    def search_property_owner(self, request: AcquisitionRequest) -> AcquisitionResult:
        self._validate_jurisdiction(request)
        canonical, owner_definition_id, owner_id, variants = self._owner_context(request)
        metadata = {
            "authority": "Boulder County Assessor",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "query_type": "nightly_owner_dataset_local_filter",
            "canonical_owner_name": canonical,
            "search_variants": variants,
            "dataset_url": OWNER_ADDRESS_URL,
            "dataset_workspace": BULK_DATA_WORKSPACE,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "terms_note": "Boulder County publishes the Assessor dataset for public download and documents its update/disclaimer limitations.",
            "verification_note": "A recorded owner-name result remains a discovery candidate pending identity and publication review.",
            "privacy_note": "Owner mailing-address fields are not copied into property-candidate or tracked filtered-result records.",
        }
        if request.dry_run:
            metadata["planned_bulk_asset_directory"] = (
                f"bwasset://{BULK_DATA_WORKSPACE}/{self._dataset_relative_directory().as_posix()}"
            )
            return AcquisitionResult(
                "completed",
                f"Would filter Boulder County nightly Assessor owner dataset for {canonical}",
                metadata=metadata,
            )

        dataset, dataset_uri, dataset_sha256, cache_reused = self._download_dataset()
        rows, created_date = self._matching_rows(dataset, variants)
        filtered = self._write_filtered_result(
            request,
            canonical=canonical,
            variants=variants,
            dataset_uri=dataset_uri,
            dataset_sha256=dataset_sha256,
            dataset_size_bytes=dataset.stat().st_size,
            dataset_created_date=created_date,
            rows=rows,
        )
        candidates = self._property_candidates(request, rows, canonical, owner_definition_id, owner_id)
        metadata.update(
            {
                "cache_reused": cache_reused,
                "dataset_asset_uri": dataset_uri,
                "dataset_sha256": dataset_sha256,
                "dataset_size_bytes": dataset.stat().st_size,
                "dataset_created_date": created_date,
                "matching_owner_row_count": len(rows),
                "property_candidate_count": len(candidates),
                "owner_result_parcels": [
                    candidate["identifiers"].get("parcel_number")
                    for candidate in candidates
                    if candidate["identifiers"].get("parcel_number")
                ],
            }
        )
        return AcquisitionResult(
            "completed",
            f"Archived Boulder County owner-search result for {canonical}",
            artifacts=[filtered],
            external_artifacts=[{
                "uri": dataset_uri,
                "original_filename": dataset.name,
                "media_type": "text/csv",
                "format": "csv",
                "size_bytes": dataset.stat().st_size,
                "sha256": dataset_sha256,
                "title": f"Boulder County Assessor Owner_Address.csv snapshot {datetime.now(timezone.utc).date().isoformat()}",
                "summary": "Official Boulder County Assessor bulk owner/address dataset retained outside Git and used for bounded owner discovery.",
            }],
            metadata=metadata,
            property_candidates=candidates,
        )
