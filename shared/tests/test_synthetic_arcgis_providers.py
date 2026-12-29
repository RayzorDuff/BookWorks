"""Offline tests for the ArcGIS-backed adapters. All data is invented."""
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse

from shared.providers.arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from shared.providers.base import AcquisitionRequest, ProviderError, ProviderSchemaError
from shared.providers.colorado_public_parcels import ColoradoPublicParcelsProvider
from shared.providers.costilla_county import CostillaCountyProvider
from shared.providers.denver_county import DenverCountyProvider
from shared.providers.jefferson_county import JeffersonCountyProvider
from shared.providers.larimer_county import LarimerCountyProvider
from shared.providers.logan_county_gis import LoganCountyGISProvider
from shared.providers.nebraska_statewide_parcels import NebraskaStatewideParcelsProvider
from shared.providers.weld_gis import WeldCountyGISProvider

LAYER = "https://example.invalid/arcgis/rest/services/Sample/FeatureServer/0"
SQUARE = {"rings": [[[-104.0, 40.0], [-104.0, 40.1], [-103.9, 40.1], [-103.9, 40.0], [-104.0, 40.0]]]}
CHANGED = {"results": []}  # a response that no longer has the "features" array


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.status = 200

    def read(self) -> bytes:
        return self.body

    def close(self) -> None:
        pass


def client(route):
    """route(path, query) -> JSON-serializable payload or raw bytes."""
    def opener(req, timeout):
        parsed = urlparse(req.full_url)
        payload = route(parsed.path, {k: v[0] for k, v in parse_qs(parsed.query).items()})
        return FakeResponse(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    return ArcGISRESTClient(opener=opener)


def fixed(payload):
    return client(lambda path, query: payload)


def features(*attributes, geometry=None):
    return {"features": [
        {"attributes": a, **({"geometry": geometry} if geometry else {})} for a in attributes]}


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_provider(self, provider, operation, parameters, aoi=None):
        return provider.execute(AcquisitionRequest(
            "job-synthetic", provider.name, operation, parameters, self.root, aoi=aoi))

    def assert_changed_shape_rejected(self, cls, operation, parameters):
        for bad in (CHANGED, {"error": {"message": "Invalid field"}}, b"<html>maintenance</html>"):
            with self.subTest(response=str(bad)):
                with self.assertRaises(ProviderError):
                    self.run_provider(cls(client=fixed(bad)), operation, dict(parameters))


class GenericArcGISTests(_Base):
    def test_query_point_creates_aoi(self):
        provider = ArcGISFeatureServiceProvider(client=fixed(features({"OBJECTID": 7}, geometry=SQUARE)))
        result = self.run_provider(provider, "query_point", {
            "layer_url": LAYER, "point": [-103.95, 40.05], "create_aoi": True})
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.metadata["feature_count"], 1)
        self.assertEqual(result.aois[0]["source_feature_id"], "7")
        self.assertEqual(result.aois[0]["geometry"]["type"], "Polygon")

    def test_pagination_follows_transfer_limit(self):
        def route(path, query):
            first = query["resultOffset"] == "0"
            return {**features({"OBJECTID": 1 if first else 2}), "exceededTransferLimit": first}
        result = self.run_provider(ArcGISFeatureServiceProvider(client=client(route)),
                                   "download_features", {"layer_url": LAYER})
        self.assertEqual((result.metadata["feature_count"], result.metadata["page_count"]), (2, 2))

    def test_changed_response_fails_closed(self):
        self.assert_changed_shape_rejected(ArcGISFeatureServiceProvider, "download_features", {"layer_url": LAYER})

    def test_ambiguous_single_feature_is_partial(self):
        provider = ArcGISFeatureServiceProvider(client=fixed(features({"OBJECTID": 1}, {"OBJECTID": 2})))
        result = self.run_provider(provider, "download_features", {
            "layer_url": LAYER, "require_single_feature": True, "create_aoi": True})
        self.assertEqual((result.status, result.aois), ("partial", []))


class OwnerLayerTests(_Base):
    PARAMS = {"owner_name": "Example, Avery"}

    def test_denver_parses_owner(self):
        payload = features({"OWNER_NAME": "EXAMPLE, AVERY", "SCHEDNUM": "9999000000001",
                            "SITUS_ADDRESS_LINE1": "100 Example Road", "SITUS_CITY": "Sampletown",
                            "SITUS_STATE": "CO", "LAND_AREA": 43560, "RES_ORIG_YEAR_BUILT": 1900},
                           {"OWNER_NAME": "PLACEHOLDER, JORDAN", "SCHEDNUM": "9999000000002"})
        result = self.run_provider(DenverCountyProvider(client=fixed(payload)),
                                   "search_property_owner", dict(self.PARAMS))
        [candidate] = result.property_candidates
        self.assertEqual(candidate["identifiers"]["schedule_number"], "9999000000001")
        self.assertEqual(candidate["property"]["acreage"], 1.0)
        self.assertEqual(candidate["property"]["year_built"], 1900)
        self.assertEqual(candidate["property"]["property_address"], "100 Example Road, Sampletown CO")

    def test_jefferson_parses_secondary_owner(self):
        payload = features({"OWNNAM": "PLACEHOLDER, JORDAN", "OWNNAM2": "EXAMPLE, AVERY", "OWNNAM3": None,
                            "AIN": "999900000001", "SCH": "999001", "TOTACR": "2.5",
                            "PRPADDRESS": "100 Example Road", "PRPCTYNAM": "Sampletown"})
        result = self.run_provider(JeffersonCountyProvider(client=fixed(payload)),
                                   "search_property_owner", dict(self.PARAMS))
        [candidate] = result.property_candidates
        self.assertEqual(candidate["identifiers"]["parcel_number"], "999900000001")
        self.assertEqual(candidate["property"]["acreage"], 2.5)
        self.assertEqual(len(candidate["ownership"]["observed_names"]), 2)

    def test_changed_response_fails_closed(self):
        for cls in (DenverCountyProvider, JeffersonCountyProvider):
            self.assert_changed_shape_rejected(cls, "search_property_owner", self.PARAMS)

    def test_renamed_owner_attribute_fails_closed(self):
        for cls in (DenverCountyProvider, JeffersonCountyProvider):
            with self.assertRaisesRegex(ProviderSchemaError, "layout/schema changed"):
                self.run_provider(cls(client=fixed(features({"OWNER_RENAMED": "EXAMPLE, AVERY"}))),
                                  "search_property_owner", dict(self.PARAMS))

    def test_empty_features_array_is_a_genuine_zero(self):
        for cls in (DenverCountyProvider, JeffersonCountyProvider):
            result = self.run_provider(cls(client=fixed(features())), "search_property_owner", dict(self.PARAMS))
            self.assertEqual((result.status, result.property_candidates), ("completed", []))


class RenamedSchemaTests(_Base):
    def assert_schema_error(self, provider, operation, parameters, aoi=None):
        with self.assertRaises(ProviderSchemaError):
            self.run_provider(provider, operation, parameters, aoi=aoi)

    def test_non_object_features(self):
        provider = ArcGISFeatureServiceProvider(client=fixed({"features": ["renamed"]}))
        self.assert_schema_error(provider, "download_features", {"layer_url": LAYER})

    def test_clipping_without_readable_geometry(self):
        aoi = {"id": "aoi-sample", "geometry": {"type": "Polygon", "coordinates": SQUARE["rings"]}}
        params = {"layer_url": LAYER, "clip_to_aoi": True}
        self.assert_schema_error(ArcGISFeatureServiceProvider(client=fixed(features({"OBJECTID": 1}))),
                                 "query_geometry", params, aoi=aoi)
        result = self.run_provider(ArcGISFeatureServiceProvider(client=fixed(features())),
                                   "query_geometry", dict(params), aoi=aoi)
        self.assertEqual((result.status, result.metadata["feature_count"]), ("completed", 0))

    def test_colorado_public_parcel_renamed_identifiers(self):
        provider = ColoradoPublicParcelsProvider(client=fixed(features({"countyFips": "123", "renamed": "1"})))
        self.assert_schema_error(provider, "search_parcel", {"county": "Weld", "parcel_number": "999900000001"})
        provider = ColoradoPublicParcelsProvider(client=fixed(features()))
        result = self.run_provider(provider, "search_parcel", {"county": "Weld", "parcel_number": "999900000001"})
        self.assertEqual((result.status, result.aois), ("partial", []))

    def test_nebraska_statewide_renamed_identifier(self):
        params = {"county": "Deuel", "parcel_number": "999900000001"}
        provider = NebraskaStatewideParcelsProvider(client=fixed(features({"renamed": "1"})))
        self.assert_schema_error(provider, "search_parcel", dict(params))
        result = self.run_provider(NebraskaStatewideParcelsProvider(client=fixed(features())),
                                   "search_parcel", dict(params))
        self.assertEqual((result.status, result.metadata["result_count"]), ("completed", 0))


class ParcelAdapterTests(_Base):
    def test_costilla_parcel(self):
        provider = CostillaCountyProvider(client=fixed(
            features({"OBJECTID": 1, "ParcelNum": "999900000001"}, geometry=SQUARE)))
        result = self.run_provider(provider, "search_parcel", {"parcel": "999900000001"})
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.aois[0]["id"], "aoi-costilla-parcel-999900000001")
        self.assert_changed_shape_rejected(CostillaCountyProvider, "search_parcel", {"parcel": "999900000001"})

    def test_logan_gis_parcel(self):
        attrs = {"OBJECTID": 1, "parcelid": "999900000001", "statedarea": "12.5 AC",
                 "ownernme1": "EXAMPLE, AVERY"}
        provider = LoganCountyGISProvider(client=fixed(features(attrs, geometry=SQUARE)))
        result = self.run_provider(provider, "search_parcel", {
            "parcel_number": "999900000001", "expected_owner_token": "example"})
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.metadata["reported_stated_area_acres"], 12.5)
        self.assertEqual(len(result.aois), 1)
        with self.assertRaisesRegex(ProviderError, "expected owner token"):
            self.run_provider(provider, "search_parcel", {
                "parcel_number": "999900000001", "expected_owner_token": "placeholder"})

    def test_logan_gis_unrecognized_results(self):
        provider = LoganCountyGISProvider(client=fixed(features({"renamed": "999900000001"}, geometry=SQUARE)))
        with self.assertRaisesRegex(ProviderSchemaError, "layout/schema changed"):
            self.run_provider(provider, "search_parcel", {"parcel_number": "999900000001"})
        result = self.run_provider(LoganCountyGISProvider(client=fixed(features())), "search_parcel",
                                   {"parcel_number": "999900000001"})
        self.assertEqual((result.status, result.aois), ("partial", []))
        self.assert_changed_shape_rejected(LoganCountyGISProvider, "search_parcel",
                                           {"parcel_number": "999900000001"})

    def test_weld_gis_parcel(self):
        def route(path, query):
            if path.endswith("/query"):
                self.assertEqual(query["where"], "PARCEL='999900000001'")
                return features({"OBJECTID": 1, "PARCEL": "999900000001"}, geometry=SQUARE)
            return {"fields": [{"name": "OBJECTID"}, {"name": "PARCEL"}]}
        result = self.run_provider(WeldCountyGISProvider(client=client(route)), "search_parcel",
                                   {"parcel": "999900000001", "layer_url": LAYER})
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.metadata["parcel_field"], "PARCEL")
        self.assertEqual(len(result.aois), 1)

    def test_weld_gis_changed_schema_fails_closed(self):
        provider = WeldCountyGISProvider(client=fixed({"fields": [{"name": "SOMETHING_ELSE"}]}))
        with self.assertRaisesRegex(ProviderError, "Could not identify the parcel-number field"):
            self.run_provider(provider, "search_parcel", {"parcel": "999900000001", "layer_url": LAYER})

    def test_larimer_parcel_and_account_dataset(self):
        arcgis = fixed(features({"OBJECTID": 1, "PARCELNUM": "999900000001"}, geometry=SQUARE))
        result = self.run_provider(LarimerCountyProvider(client=arcgis), "search_parcel",
                                   {"parcel": "999900000001"})
        self.assertEqual((result.status, len(result.aois)), ("completed", 1))
        csv_body = (b"PARCELNO,ACCOUNTNO,SITUSADDRESS,SHORTLEGALDESCRIPTION,LANDGROSSACRES,RUNDATE\n"
                    b"999900000001,X0000001,100 Example Road,LOT 1,1.0,2000-01-01\n")
        provider = LarimerCountyProvider(dataset_opener=lambda req, timeout: FakeResponse(csv_body))
        result = self.run_provider(provider, "search_identifier", {"account": "X0000001"})
        self.assertEqual((result.status, result.metadata["match_count"]), ("completed", 1))
        result = self.run_provider(provider, "search_identifier", {"account": "X0000009"})
        self.assertEqual(result.status, "partial")

    def test_larimer_changed_responses_fail_closed(self):
        provider = LarimerCountyProvider(dataset_opener=lambda req, timeout: FakeResponse(b"PARCEL,ACCT\n1,2\n"))
        with self.assertRaisesRegex(ProviderError, "schema changed"):
            self.run_provider(provider, "search_identifier", {"account": "X0000001"})
        self.assert_changed_shape_rejected(LarimerCountyProvider, "search_parcel", {"parcel": "999900000001"})

    def test_colorado_public_parcel(self):
        attrs = {"OBJECTID": 1, "countyName": "Weld", "countyFips": "123",
                 "parcel_id": "9999-00-000-001", "owner": "EXAMPLE AVERY", "landAcres": 3.0}
        provider = ColoradoPublicParcelsProvider(client=fixed(features(attrs, geometry=SQUARE)))
        result = self.run_provider(provider, "search_parcel", {
            "county": "Weld", "parcel_number": "999900000001", "expected_assessor_acres": 2.0})
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.metadata["reported_parcel_id"], "9999-00-000-001")
        self.assertEqual(result.metadata["acreage_difference_from_assessor"], 1.0)
        self.assertEqual(len(result.aois), 1)

    def test_colorado_public_parcel_unmatched_and_changed(self):
        other = {"countyFips": "123", "parcel_id": "999900000009"}
        params = {"county": "Weld", "parcel_number": "999900000001"}
        provider = ColoradoPublicParcelsProvider(client=fixed(features(other, geometry=SQUARE)))
        result = self.run_provider(provider, "search_parcel", dict(params))
        self.assertEqual((result.status, result.aois), ("partial", []))
        self.assert_changed_shape_rejected(ColoradoPublicParcelsProvider, "search_parcel", params)


if __name__ == "__main__":
    unittest.main()
