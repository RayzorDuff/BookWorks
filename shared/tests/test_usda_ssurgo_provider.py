from email.message import Message
import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.usda_ssurgo import SoilDataAccessClient, USDASSURGOProvider


class FakeResponse:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode("utf-8")
        self.status = 200
        self.headers = Message()
        self.closed = False

    def read(self): return self.body
    def close(self): self.closed = True


class RecordingOpener:
    def __init__(self, payload):
        self.payload = payload
        self.requests = []

    def __call__(self, req, timeout):
        self.requests.append(req)
        return FakeResponse(self.payload)


class ErrorOpener:
    def __call__(self, req, timeout):
        raise HTTPError(req.full_url, 503, "Unavailable", Message(), None)


class USDASSURGOProviderTests(unittest.TestCase):
    def aoi(self):
        return {
            "id": "aoi-test-parcel",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[-104.50, 40.33], [-104.48, 40.33], [-104.48, 40.35], [-104.50, 40.35], [-104.50, 40.33]]],
            },
        }

    def test_query_geometry_posts_controlled_ssurgo_query_and_archives(self):
        payload = {"Table": [
            ["mukey", "musym", "muname", "nationalmusym", "farmlndcl", "areasymbol", "areaname"],
            ["123", "Aa", "Example loam", "A1", "Prime farmland if irrigated", "CO123", "Example Area"],
        ]}
        opener = RecordingOpener(payload)
        provider = USDASSURGOProvider(SoilDataAccessClient(opener=opener))
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-ssurgo", "usda-ssurgo", "query_geometry",
                {"aoi_id": "aoi-test-parcel"}, Path(tmp), aoi=self.aoi(),
            ))
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.metadata["record_count"], 1)
            self.assertEqual(result.metadata["mukeys"], ["123"])
            self.assertEqual(len(result.artifacts), 1)
            archived = json.loads(result.artifacts[0].read_text())
            self.assertEqual(archived["records"][0]["muname"], "Example loam")
            self.assertIn("SDA_Get_Mukey_from_intersection_with_WktWgs84", archived["query"]["sql"])
            sent = opener.requests[0].data.decode("utf-8")
            self.assertIn("FORMAT=JSON%2BCOLUMNNAME", sent)
            self.assertIn("QUERY=", sent)

    def test_dry_run_is_network_free(self):
        opener = RecordingOpener({"Table": []})
        provider = USDASSURGOProvider(SoilDataAccessClient(opener=opener))
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-ssurgo-dry", "usda-ssurgo", "query_geometry",
                {"aoi_id": "aoi-test-parcel"}, Path(tmp), dry_run=True, aoi=self.aoi(),
            ))
            self.assertEqual(result.status, "completed")
            self.assertEqual(opener.requests, [])
            self.assertFalse(any(Path(tmp).rglob("*")))

    def test_response_shape_change_fails_closed(self):
        provider = USDASSURGOProvider(SoilDataAccessClient(opener=RecordingOpener({"Unexpected": []})))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError, "missing Table"):
                provider.execute(AcquisitionRequest(
                    "acq-ssurgo", "usda-ssurgo", "query_geometry",
                    {"aoi_id": "aoi-test-parcel"}, Path(tmp), aoi=self.aoi(),
                ))

    def test_transient_http_failure_is_retryable(self):
        provider = USDASSURGOProvider(SoilDataAccessClient(opener=ErrorOpener()))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ProviderError) as ctx:
                provider.execute(AcquisitionRequest(
                    "acq-ssurgo", "usda-ssurgo", "query_geometry",
                    {"aoi_id": "aoi-test-parcel"}, Path(tmp), aoi=self.aoi(),
                ))
            self.assertTrue(ctx.exception.retryable)


if __name__ == "__main__":
    unittest.main()
