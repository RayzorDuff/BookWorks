#!/usr/bin/env python3
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import re
from typing import Any

from .arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from .base import AcquisitionRequest, AcquisitionResult, ProviderError, ProviderSchemaError
from .spatial import esri_geometry_to_geojson, geometry_bounds, geometry_sha256


LAYER_URL = "https://gis.colorado.gov/public/rest/services/Address_and_Parcel/Colorado_Public_Parcels/FeatureServer/0"
PUEBLO_PARCEL_LAYER_URL = "https://maps.co.pueblo.co.us/outside/rest/services/Landbase/PuebloCounty_Parcels/MapServer/1"
PUEBLO_OUT_FIELDS = "OBJECTID,PAR_TXT,ParcelNumb,OwnerName,LegalDescr,Zoning"
COUNTY_FIPS = {
    "boulder": "013",
    "costilla": "023",
    "denver": "031",
    "jefferson": "059",
    "larimer": "069",
    "logan": "075",
    "pueblo": "101",
    "weld": "123",
}
OUT_FIELDS = ",".join((
    "OBJECTID", "countyName", "countyFips", "parcel_id", "account",
    "situsAdd", "sitAddCty", "sitAddZip", "owner", "owner2", "legalDesc",
    "landSqft", "landAcres", "zoningCode", "zoningDesc", "landUseCde",
    "landUseDsc", "saleDate", "salePrice", "apprValTot", "asedValTot",
    "URL", "dateReceived",
))


def _sql_literal(value: str) -> str:
    return value.replace("'", "''")


def _norm_identifier(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


def _street_prefix(value: str) -> str:
    """Return a conservative street-only prefix for an address fallback query."""
    text = str(value or "").strip()
    if not text:
        return ""
    if "," in text:
        text = text.split(",", 1)[0]
    return re.sub(r"\s+", " ", text).strip()


class ColoradoPublicParcelsProvider(ArcGISFeatureServiceProvider):
    """Acquire a known Colorado parcel from the OIT statewide public parcel composite.

    The composite is assembled by Colorado OIT from county, municipal, and regional
    parcel sources and is useful as a reusable polygon baseline. It is not a legal
    survey and does not replace the county assessor or recorder for controlling
    ownership, acreage, or title history.

    Provider v2 accepts either county parcel identifiers or county account numbers.
    If those exact identifiers return no feature and a situs address was supplied,
    one bounded street-prefix fallback is attempted. Returned identifiers are
    normalized for punctuation before acceptance, which avoids treating county
    formatting differences such as ``12-345-67-890`` versus ``1234567890`` as a
    mismatch while still failing closed on ambiguous results.

    Provider v3 adds one authoritative Pueblo County GIS fallback when the statewide
    OIT composite has no verified feature. The county parcel service is queried by
    the normalized Pueblo parcel number and remains bounded to one exact-property
    lookup; no owner-name or broad county scrape is performed.

    Provider v4 additionally accepts a bounded point locator. This is intended for
    BookWorks-acquired market observations or authoritative address points where an
    exact parcel identifier is not yet known. The statewide parcel layer is queried
    only at that point and fails closed if more than one parcel intersects it. The
    returned parcel polygon becomes the durable geometry; the seed point remains
    provenance rather than a promoted parcel fact.
    """

    name = "colorado-public-parcels"
    version = "4"
    supported_operations = ("search_parcel",)

    def __init__(self, client: ArcGISRESTClient | None = None) -> None:
        super().__init__(client=client)

    @staticmethod
    def _required_county(request: AcquisitionRequest) -> tuple[str, str]:
        state = str(request.parameters.get("state") or "CO").strip().upper()
        county = str(request.parameters.get("county") or "").strip()
        if state != "CO" or not county:
            raise ProviderError("Colorado public parcel lookup requires state=CO and county")
        explicit_fips = str(request.parameters.get("county_fips") or "").strip()
        if explicit_fips:
            if not re.fullmatch(r"\d{3}", explicit_fips):
                raise ProviderError("county_fips must be a three-digit Colorado county FIPS code")
            return county, explicit_fips
        key = county.casefold().removesuffix(" county").strip()
        try:
            return county, COUNTY_FIPS[key]
        except KeyError as exc:
            raise ProviderError(
                "Colorado public parcel lookup needs county_fips for counties not yet in the reusable BookWorks mapping"
            ) from exc

    @staticmethod
    def _lookup_context(request: AcquisitionRequest) -> tuple[str | None, str | None, str | None, tuple[float, float] | None]:
        parcel = None
        for field in ("parcel_number", "parcel_id", "parcel"):
            value = request.parameters.get(field)
            if value is not None and str(value).strip():
                parcel = str(value).strip()
                break
        account = None
        for field in ("account_number", "account"):
            value = request.parameters.get(field)
            if value is not None and str(value).strip():
                account = str(value).strip()
                break
        address = None
        for field in ("situs_address", "address"):
            value = request.parameters.get(field)
            if value is not None and str(value).strip():
                address = str(value).strip()
                break
        point: tuple[float, float] | None = None
        raw_point = request.parameters.get("point")
        if isinstance(raw_point, (list, tuple)) and len(raw_point) >= 2:
            point = (float(raw_point[0]), float(raw_point[1]))
        elif request.parameters.get("longitude") is not None and request.parameters.get("latitude") is not None:
            point = (float(request.parameters["longitude"]), float(request.parameters["latitude"]))
        if point is not None:
            lon, lat = point
            if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
                raise ProviderError("Colorado public parcel point must be [longitude, latitude] in WGS84")
        if not any((parcel, account, address, point)):
            raise ProviderError(
                "Colorado public parcel lookup requires parcel_number, account_number, situs_address, or point"
            )
        return parcel, account, address, point

    @staticmethod
    def _identifier_where(county_fips: str, parcel: str | None, account: str | None) -> str | None:
        clauses: list[str] = []
        if parcel:
            literal = _sql_literal(parcel)
            clauses.extend((f"parcel_id = '{literal}'", f"account = '{literal}'"))
        if account and account != parcel:
            clauses.append(f"account = '{_sql_literal(account)}'")
        clauses = list(dict.fromkeys(clauses))
        if not clauses:
            return None
        return f"countyFips = '{county_fips}' AND ({' OR '.join(clauses)})"

    @staticmethod
    def _address_where(county_fips: str, address: str | None) -> str | None:
        street = _street_prefix(address or "")
        if not street:
            return None
        return f"countyFips = '{county_fips}' AND UPPER(situsAdd) LIKE '{_sql_literal(street.upper())}%'"

    @staticmethod
    def _feature_matches_request(
        attrs: dict[str, Any], *, parcel: str | None, account: str | None, address: str | None
    ) -> bool:
        requested_ids = {_norm_identifier(value) for value in (parcel, account) if value}
        reported_ids = {
            _norm_identifier(attrs.get("parcel_id")),
            _norm_identifier(attrs.get("account")),
        } - {""}
        if requested_ids and requested_ids & reported_ids:
            return True
        street = _norm_identifier(_street_prefix(address or ""))
        reported_street = _norm_identifier(attrs.get("situsAdd"))
        return bool(street and reported_street and reported_street.startswith(street))

    @staticmethod
    def _pueblo_parcel_where(parcel: str | None) -> str | None:
        normalized = re.sub(r"[^0-9]", "", str(parcel or ""))
        if not normalized:
            return None
        clauses = [f"PAR_TXT = '{_sql_literal(normalized)}'"]
        try:
            clauses.append(f"ParcelNumb = {int(normalized)}")
        except ValueError:
            pass
        return " OR ".join(clauses)

    @staticmethod
    def _pueblo_feature_matches(attrs: dict[str, Any], parcel: str | None) -> bool:
        requested = _norm_identifier(parcel)
        if not requested:
            return False
        return requested in {
            _norm_identifier(attrs.get("PAR_TXT")),
            _norm_identifier(attrs.get("ParcelNumb")),
        }

    @staticmethod
    def _require_attributes(features: list[dict[str, Any]], names: tuple[str, ...]) -> None:
        """Fail when features cannot be compared because the match attributes are gone."""
        for feature in features:
            attrs = feature.get("attributes")
            if not isinstance(attrs, dict) or not any(name in attrs for name in names):
                raise ProviderSchemaError(f"Parcel feature lacks the {'/'.join(names)} attribute(s)")

    def search_parcel(self, request: AcquisitionRequest) -> AcquisitionResult:
        county, county_fips = self._required_county(request)
        parcel, account, address, point = self._lookup_context(request)
        identity_label = parcel or account or _street_prefix(address or "") or (
            f"point-{point[1]:.6f}-{point[0]:.6f}" if point is not None else "property"
        )
        aoi_id = str(
            request.parameters.get("output_aoi_id")
            or f"aoi-{county.casefold().replace(' county', '').replace(' ', '-')}-parcel-{re.sub(r'[^0-9a-z]+', '-', str(identity_label).lower()).strip('-')}"
        )
        lookup_attempts: list[dict[str, Any]] = []
        identifier_where = self._identifier_where(county_fips, parcel, account)
        address_where = self._address_where(county_fips, address)
        planned_wheres = [where for where in (identifier_where, address_where) if where]
        metadata: dict[str, Any] = {
            "authority": "Colorado Governor's Office of Information Technology (OIT) GIS / county-supplied public parcel composite",
            "provider": self.name,
            "provider_version": self.version,
            "operation": request.operation,
            "state": "CO",
            "county": county,
            "county_fips": county_fips,
            "parcel_number": parcel,
            "account_number": account,
            "situs_address": address,
            "point": list(point) if point is not None else None,
            "point_crs": "EPSG:4326" if point is not None else None,
            "layer_url": LAYER_URL,
            "planned_wheres": planned_wheres,
            "out_fields": OUT_FIELDS,
            "planned_output_aoi_id": aoi_id,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "verification_note": (
                "Statewide public parcel polygons are aggregated from county/municipal/regional sources and are a reusable mapping baseline, not a legal survey. "
                "County assessor/recorder evidence remains controlling for ownership, administrative acreage, and title history."
            ),
        }
        if request.dry_run:
            metadata["planned_archive_directory"] = f"{self.name}/{request.job_id}"
            return AcquisitionResult(
                "completed",
                f"Would query Colorado public parcels for {county} County property {identity_label} and create {aoi_id}",
                metadata=metadata,
            )

        features: list[dict[str, Any]] = []
        selected_where: str | None = None
        pages: list[dict[str, Any]] = []
        for kind, where in (("identifier", identifier_where), ("address_fallback", address_where)):
            if not where:
                continue
            result_features, result_pages = self.client.query_features(
                LAYER_URL,
                where=where,
                out_fields=OUT_FIELDS,
                return_geometry=True,
                out_sr=4326,
            )
            self._require_attributes(
                result_features, ("parcel_id", "account") if kind == "identifier" else ("situsAdd",)
            )
            matched = []
            for feature in result_features:
                attrs = feature.get("attributes")
                if isinstance(attrs, dict) and self._feature_matches_request(
                    attrs, parcel=parcel, account=account, address=address
                ):
                    matched.append(feature)
            lookup_attempts.append({
                "kind": kind,
                "where": where,
                "raw_result_count": len(result_features),
                "matched_result_count": len(matched),
            })
            if matched:
                features = matched
                pages = result_pages
                selected_where = where
                break

        if not features and point is not None:
            point_where = f"countyFips = '{county_fips}'"
            result_features, result_pages = self.client.query_features(
                LAYER_URL,
                where=point_where,
                out_fields=OUT_FIELDS,
                return_geometry=True,
                out_sr=4326,
                geometry={"x": point[0], "y": point[1], "spatialReference": {"wkid": 4326}},
                geometry_type="esriGeometryPoint",
                spatial_rel="esriSpatialRelIntersects",
            )
            self._require_attributes(result_features, ("countyFips",))
            matched = []
            for feature in result_features:
                attrs = feature.get("attributes")
                if isinstance(attrs, dict) and str(attrs.get("countyFips") or "").strip() == county_fips:
                    matched.append(feature)
            lookup_attempts.append({
                "kind": "point_geometry",
                "where": point_where,
                "point": [point[0], point[1]],
                "raw_result_count": len(result_features),
                "matched_result_count": len(matched),
            })
            if matched:
                features = matched
                pages = result_pages
                selected_where = point_where

        selected_layer_url = LAYER_URL
        selected_authority = metadata["authority"]
        selected_source_kind = "colorado_oit_statewide_composite"
        if not features and county.casefold().removesuffix(" county").strip() == "pueblo":
            pueblo_where = self._pueblo_parcel_where(parcel)
            if pueblo_where:
                result_features, result_pages = self.client.query_features(
                    PUEBLO_PARCEL_LAYER_URL,
                    where=pueblo_where,
                    out_fields=PUEBLO_OUT_FIELDS,
                    return_geometry=True,
                    out_sr=4326,
                )
                self._require_attributes(result_features, ("PAR_TXT", "ParcelNumb"))
                matched = []
                for feature in result_features:
                    attrs = feature.get("attributes")
                    if isinstance(attrs, dict) and self._pueblo_feature_matches(attrs, parcel):
                        matched.append(feature)
                lookup_attempts.append({
                    "kind": "pueblo_county_parcel_fallback",
                    "where": pueblo_where,
                    "layer_url": PUEBLO_PARCEL_LAYER_URL,
                    "raw_result_count": len(result_features),
                    "matched_result_count": len(matched),
                })
                if matched:
                    features = matched
                    pages = result_pages
                    selected_where = pueblo_where
                    selected_layer_url = PUEBLO_PARCEL_LAYER_URL
                    selected_authority = "Pueblo County GIS"
                    selected_source_kind = "pueblo_county_parcel_service"

        payload = {
            "layer_url": selected_layer_url,
            "county": county,
            "county_fips": county_fips,
            "parcel_number": parcel,
            "account_number": account,
            "situs_address": address,
            "lookup_attempts": lookup_attempts,
            "selected_where": selected_where,
            "features": features,
            "page_count": len(pages),
        }
        artifact = self._archive(request, payload, "parcel")
        metadata.update({
            "lookup_attempts": lookup_attempts,
            "selected_where": selected_where,
            "selected_layer_url": selected_layer_url,
            "selected_authority": selected_authority,
            "selected_source_kind": selected_source_kind,
            "result_count": len(features),
            "response_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
        })
        if len(features) == 0:
            return AcquisitionResult(
                "partial",
                f"Colorado public parcel composite returned no verified feature for {county} County property {identity_label}",
                artifacts=[artifact],
                metadata=metadata,
            )
        if len(features) > 1:
            raise ProviderError(
                f"Colorado public parcel composite returned {len(features)} matching records for county={county} property={identity_label}; manual review required"
            )

        feature = features[0]
        attrs = feature.get("attributes")
        if not isinstance(attrs, dict):
            raise ProviderError("Colorado public parcel feature is missing attributes")
        pueblo_selected = selected_source_kind == "pueblo_county_parcel_service"
        if pueblo_selected:
            if not self._pueblo_feature_matches(attrs, parcel):
                raise ProviderError("Pueblo County parcel result does not match the requested parcel identifier")
        else:
            reported_fips = str(attrs.get("countyFips") or "").strip()
            point_only = point is not None and not any((parcel, account, address))
            if reported_fips != county_fips or (
                not point_only and not self._feature_matches_request(
                    attrs, parcel=parcel, account=account, address=address
                )
            ):
                raise ProviderError(
                    "Colorado public parcel result does not match the requested county and property identifiers"
                )
        geometry = esri_geometry_to_geojson(feature.get("geometry"))
        bounds = list(geometry_bounds(geometry))
        digest = geometry_sha256(geometry)

        if pueblo_selected:
            reported = {
                "reported_county_name": "Pueblo",
                "reported_parcel_id": attrs.get("PAR_TXT") or attrs.get("ParcelNumb"),
                "reported_account": None,
                "reported_situs_address": address,
                "reported_owner": attrs.get("OwnerName"),
                "reported_owner2": None,
                "reported_land_acres": None,
                "reported_legal_description": attrs.get("LegalDescr"),
                "reported_zoning_code": attrs.get("Zoning"),
                "reported_zoning_description": None,
                "reported_land_use_code": None,
                "reported_land_use_description": None,
                "reported_sale_date": None,
                "reported_date_received": None,
            }
        else:
            reported = {
                "reported_county_name": attrs.get("countyName"),
                "reported_parcel_id": attrs.get("parcel_id"),
                "reported_account": attrs.get("account"),
                "reported_situs_address": attrs.get("situsAdd"),
                "reported_owner": attrs.get("owner"),
                "reported_owner2": attrs.get("owner2"),
                "reported_land_acres": attrs.get("landAcres"),
                "reported_legal_description": attrs.get("legalDesc"),
                "reported_zoning_code": attrs.get("zoningCode"),
                "reported_zoning_description": attrs.get("zoningDesc"),
                "reported_land_use_code": attrs.get("landUseCde"),
                "reported_land_use_description": attrs.get("landUseDsc"),
                "reported_sale_date": attrs.get("saleDate"),
                "reported_date_received": attrs.get("dateReceived"),
            }
        metadata.update(reported)
        metadata.update({
            "geometry_sha256": digest,
            "geometry_bounds": bounds,
        })
        if request.parameters.get("expected_assessor_acres") is not None and metadata.get("reported_land_acres") is not None:
            expected = float(request.parameters["expected_assessor_acres"])
            reported = float(metadata["reported_land_acres"])
            metadata["expected_assessor_acres"] = expected
            metadata["acreage_difference_from_assessor"] = reported - expected

        aoi = {
            "id": aoi_id,
            "title": str(request.parameters.get("aoi_title") or f"{county} County property {identity_label}"),
            "summary": (
                f"Colorado OIT statewide public parcel geometry for {county} County property {identity_label}; "
                "county assessor/recorder records remain controlling for administrative and title facts."
            ),
            "geometry": geometry,
            "crs": {"wkid": 4326, "name": "WGS 84"},
            "source_url": selected_layer_url,
            "source_layer": selected_layer_url,
            "source_feature_id": str(attrs.get("OBJECTID")) if attrs.get("OBJECTID") is not None else None,
            "geometry_sha256": digest,
        }
        return AcquisitionResult(
            "completed",
            f"Archived Colorado public parcel geometry for {county} County property {identity_label}",
            artifacts=[artifact],
            metadata=metadata,
            aois=[aoi],
        )
