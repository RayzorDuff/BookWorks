from pathlib import Path
import tempfile
import unittest

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.nebraska_statewide_parcels import NebraskaStatewideParcelsProvider


class FakeClient:
    def __init__(self, features):
        self.features = features
        self.calls = []

    def query_features(self, layer_url, **kwargs):
        self.calls.append((layer_url, kwargs))
        return self.features, [{"features": self.features}]


FEATURE = {
    "attributes": {
        "OBJECTID": 4,
        "State_PID": "NE033-12345",
        "Parcel_ID": "12345",
        "Ph_Full_Address": "100 COUNTY ROAD, SIDNEY NE 69162",
        "Legal_Description": "SEC 1 T14N R49W",
        "Acres_Deeded": 160.0,
        "GIS_Acres": 159.8,
        "County_ID": "033",
        "Total_Assessed_Value": 250000.0,
        "Classification_Code": "AG",
        "Property_SubClass": "AG LAND",
        "Irrigation_Type": "DRY",
        "Sales_Date": 1700000000000,
        "Sales_Value": 100000.0,
        "BuildingYear": None,
    },
    "geometry": {"rings": []},
}


class NebraskaStatewideParcelsProviderTests(unittest.TestCase):
    def request(self, root: Path, parameters=None, dry_run=False):
        return AcquisitionRequest(
            "acq-ne-parcel-test",
            "nebraska-statewide-parcels",
            "search_parcel",
            parameters or {"state": "NE", "county": "Cheyenne", "parcel_number": "12345"},
            root,
            dry_run,
        )

    def test_queries_county_and_parcel_and_archives_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient([FEATURE])
            result = NebraskaStatewideParcelsProvider(client=client).execute(self.request(Path(tmp)))
            self.assertEqual(result.status, "completed")
            self.assertEqual(len(result.artifacts), 1)
            self.assertEqual(result.property_candidates, [])
            where = client.calls[0][1]["where"]
            self.assertIn("County_ID = '033'", where)
            self.assertIn("Parcel_ID = '12345'", where)
            self.assertEqual(result.metadata["state_pid"], "NE033-12345")
            self.assertEqual(result.metadata["reported_deeded_acres"], 160.0)
            self.assertEqual(result.metadata["reported_classification_code"], "AG")
            self.assertEqual(result.metadata["reported_irrigation_type"], "DRY")
            self.assertFalse(result.metadata["owner_field_available"])

    def test_zero_result_is_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = NebraskaStatewideParcelsProvider(client=FakeClient([])).execute(self.request(Path(tmp)))
            self.assertEqual(result.property_candidates, [])
            self.assertEqual(result.metadata["result_count"], 0)

    def test_multiple_results_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError, "manual review required"):
                NebraskaStatewideParcelsProvider(client=FakeClient([FEATURE, FEATURE])).execute(self.request(Path(tmp)))

    def test_wrong_county_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError, "Cheyenne, Deuel, or Kimball"):
                NebraskaStatewideParcelsProvider(client=FakeClient([])).execute(self.request(Path(tmp), {"state": "NE", "county": "Douglas", "parcel_number": "1"}))

    def test_dry_run_does_not_query_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient([FEATURE])
            result = NebraskaStatewideParcelsProvider(client=client).execute(self.request(Path(tmp), dry_run=True))
            self.assertEqual(result.status, "completed")
            self.assertEqual(client.calls, [])


if __name__ == "__main__":
    unittest.main()
