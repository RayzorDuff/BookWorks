"""Offline tests for the bulk-CSV county adapter and the DWR adapter. All data is invented."""
import io
import json
from pathlib import Path
import tempfile
import unittest

from shared.providers.base import AcquisitionRequest, ProviderError, ProviderSchemaError
from shared.providers.boulder_county import BoulderCountyProvider
from shared.providers.colorado_dwr import ColoradoDWRProvider, DWRRESTClient


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.stream = io.BytesIO(body)
        self.status = 200

    def read(self, size: int = -1) -> bytes:
        return self.stream.read(size)

    def close(self) -> None:
        pass


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_provider(self, provider, operation, parameters):
        return provider.execute(AcquisitionRequest(
            "job-synthetic", provider.name, operation, parameters, self.root / "archive"))


class BoulderTests(_Base):
    OWNERS = (b"CreatedDate,strap,folio,owner_name,str_num,str,str_sfx,city,mailingAddr1\n"
              b"2000-01-01,X0000001,999900000001,\"EXAMPLE, AVERY\",100,EXAMPLE,RD,SAMPLETOWN,SECRET MAIL LINE\n"
              b"2000-01-01,X0000002,999900000002,\"PLACEHOLDER, JORDAN\",200,EXAMPLE,RD,SAMPLETOWN,OTHER\n")

    def provider(self, body):
        return BoulderCountyProvider(
            opener=lambda req, timeout: FakeResponse(body),
            asset_roots={"property-public-data": self.root / "bulk"})

    def test_owner_search_filters_and_omits_mailing_address(self):
        result = self.run_provider(self.provider(self.OWNERS), "search_property_owner",
                                   {"owner_name": "Example, Avery"})
        [candidate] = result.property_candidates
        self.assertEqual(candidate["identifiers"]["parcel_number"], "999900000001")
        self.assertEqual(candidate["property"]["property_address"], "100 EXAMPLE RD, SAMPLETOWN CO")
        self.assertNotIn("SECRET MAIL LINE", result.artifacts[0].read_text())

    def test_building_details(self):
        body = b"CreatedDate,strap,yearBuilt\n2000-01-01,X0000001,1900\n2000-01-01,X0000002,1901\n"
        result = self.run_provider(self.provider(body), "search_building_details",
                                   {"account_number": "x0000001"})
        self.assertEqual(result.metadata["matching_building_row_count"], 1)
        self.assertEqual(result.metadata["matched_accounts"], ["X0000001"])

    def test_changed_dataset_fails_closed(self):
        with self.assertRaisesRegex(ProviderError, "missing expected field"):
            self.run_provider(self.provider(b"<html>blocked</html>\n"), "search_property_owner",
                              {"owner_name": "Example, Avery"})

    def test_empty_download_fails_closed(self):
        with self.assertRaisesRegex(ProviderError, "empty"):
            self.run_provider(self.provider(b""), "search_building_details", {"account_number": "X0000001"})


class BoulderZeroResultTests(_Base):
    provider = BoulderTests.provider

    def test_dataset_without_usable_rows_fails_closed(self):
        for body in (b"CreatedDate,strap,folio,owner_name\n",
                     b"CreatedDate,strap,folio,owner_name\n2000-01-01,X0000001,999900000001,\n"):
            with self.subTest(body=body):
                with self.assertRaises(ProviderSchemaError):
                    self.run_provider(self.provider(body), "search_property_owner",
                                      {"owner_name": "Example, Avery"})

    def test_header_only_buildings_dataset_fails_closed(self):
        with self.assertRaises(ProviderSchemaError):
            self.run_provider(self.provider(b"CreatedDate,strap\n"), "search_building_details",
                              {"account_number": "X0000001"})

    def test_unmatched_owner_is_a_genuine_zero(self):
        result = self.run_provider(self.provider(BoulderTests.OWNERS), "search_property_owner",
                                   {"owner_name": "Nobody, Sample"})
        self.assertEqual((result.status, result.property_candidates), ("completed", []))


class DWRTests(_Base):
    def provider(self, payload):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return ColoradoDWRProvider(DWRRESTClient(opener=lambda req, timeout: FakeResponse(body)))

    def test_wdid_creates_point_aoi(self):
        payload = {"ResultCount": 1, "ResultList": [
            {"wdid": "9999999", "latdecdeg": 40.0, "longdecdeg": -104.0}]}
        result = self.run_provider(self.provider(payload), "search_wdid", {"wdid": "9999999"})
        self.assertEqual((result.status, result.metadata["record_count"]), ("completed", 1))
        self.assertEqual(result.aois[0]["geometry"]["coordinates"], [-104.0, 40.0])

    def test_bbox_clips_locally(self):
        payload = {"ResultList": [{"wdid": "9999991", "latdecdeg": 40.0, "longdecdeg": -104.0},
                                  {"wdid": "9999992", "latdecdeg": 41.0, "longdecdeg": -104.0}]}
        result = self.run_provider(self.provider(payload), "query_bbox", {"bbox": [-104.1, 39.9, -103.9, 40.1]})
        self.assertEqual((result.metadata["record_count"], result.metadata["returned_record_count"]), (1, 2))

    def test_unexpected_permit_is_partial(self):
        payload = {"ResultList": [{"receipt": "9999999", "permit": "111111"}]}
        result = self.run_provider(self.provider(payload), "search_well_permit",
                                   {"receipt": "9999999", "permit": "222222"})
        self.assertEqual((result.status, result.aois), ("partial", []))

    def test_changed_response_fails_closed(self):
        for bad in ({"Rows": []}, {"Message": "quota exceeded"}, b"<html></html>", "text"):
            with self.subTest(response=str(bad)):
                with self.assertRaises(ProviderError):
                    self.run_provider(self.provider(bad), "search_wdid", {"wdid": "9999999"})

    def test_renamed_coordinates_fail_closed(self):
        payload = {"ResultList": [{"wdid": "9999991", "lat": 40.0, "lon": -104.0}]}
        with self.assertRaises(ProviderSchemaError):
            self.run_provider(self.provider(payload), "query_bbox", {"bbox": [-104.1, 39.9, -103.9, 40.1]})

    def test_count_without_records_fails_closed(self):
        with self.assertRaises(ProviderSchemaError):
            self.run_provider(self.provider({"ResultCount": 3, "ResultList": []}), "search_wdid",
                              {"wdid": "9999999"})

    def test_genuine_zero_records(self):
        for payload in ({"ResultList": []}, {"ResultCount": 0}):
            result = self.run_provider(self.provider(payload), "search_wdid", {"wdid": "9999999"})
            self.assertEqual((result.status, result.metadata["record_count"]), ("completed", 0))

    def test_document_host_is_restricted(self):
        with self.assertRaisesRegex(ProviderError, "approved"):
            self.run_provider(self.provider(b"x"), "download_document",
                              {"url": "https://example.invalid/a.pdf"})


if __name__ == "__main__":
    unittest.main()
