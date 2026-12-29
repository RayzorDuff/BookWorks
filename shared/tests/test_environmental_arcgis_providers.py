from pathlib import Path
import tempfile
import unittest

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.environmental_arcgis import FEMANFHLProvider, USFWSNWIProvider


class FakeArcGISClient:
    def __init__(self):
        self.calls = []

    def query_features(self, layer_url, **kwargs):
        self.calls.append((layer_url, kwargs))
        return ([{
            "attributes": {"OBJECTID": 1, "FLD_ZONE": "X", "WETLAND_TYPE": "Freshwater Pond"},
            "geometry": {"rings": [[[-104.5,40.33],[-104.49,40.33],[-104.49,40.34],[-104.5,40.34],[-104.5,40.33]]]},
        }], [{"features": [{"attributes": {"OBJECTID": 1}}], "exceededTransferLimit": False}])

    def describe_layer(self, layer_url):
        self.calls.append((layer_url, {"describe": True}))
        return {"name": "Layer", "geometryType": "esriGeometryPolygon"}


class EnvironmentalArcGISProviderTests(unittest.TestCase):
    def aoi(self):
        return {
            "id": "aoi-test",
            "geometry": {"type": "Polygon", "coordinates": [[[-104.5,40.33],[-104.48,40.33],[-104.48,40.35],[-104.5,40.35],[-104.5,40.33]]]},
        }

    def test_fema_uses_fixed_authoritative_layer_and_archives(self):
        client = FakeArcGISClient()
        provider = FEMANFHLProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-fema", "fema-nfhl", "query_geometry", {"aoi_id": "aoi-test"}, Path(tmp), aoi=self.aoi(),
            ))
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.metadata["feature_count"], 1)
            self.assertIn("FEMA", result.metadata["authority"])
            self.assertEqual(client.calls[0][0], provider.layer_url)
            self.assertTrue(result.artifacts[0].exists())

    def test_nwi_uses_fixed_authoritative_layer(self):
        client = FakeArcGISClient()
        provider = USFWSNWIProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-nwi", "usfws-nwi", "query_geometry", {"aoi_id": "aoi-test"}, Path(tmp), aoi=self.aoi(),
            ))
            self.assertEqual(result.status, "completed")
            self.assertIn("Wetlands Inventory", result.metadata["authority"])
            self.assertEqual(client.calls[0][0], provider.layer_url)

    def test_source_specific_provider_rejects_layer_override(self):
        provider = FEMANFHLProvider(FakeArcGISClient())
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError, "fixed authoritative layer"):
                provider.execute(AcquisitionRequest(
                    "acq-fema", "fema-nfhl", "query_geometry",
                    {"aoi_id": "aoi-test", "layer_url": "https://example.test/MapServer/0"}, Path(tmp), aoi=self.aoi(),
                ))

    def test_dry_run_does_not_call_arcgis(self):
        client = FakeArcGISClient()
        provider = USFWSNWIProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-nwi", "usfws-nwi", "query_geometry", {"aoi_id": "aoi-test"}, Path(tmp), dry_run=True, aoi=self.aoi(),
            ))
            self.assertEqual(result.status, "completed")
            self.assertEqual(client.calls, [])
            self.assertFalse(any(Path(tmp).rglob("*")))


if __name__ == "__main__":
    unittest.main()

class EnvironmentalEnvelopeClippingTests(unittest.TestCase):
    def test_environmental_provider_uses_envelope_and_clips_candidates(self):
        class CandidateClient(FakeArcGISClient):
            def query_features(self, layer_url, **kwargs):
                self.calls.append((layer_url, kwargs))
                return ([
                    {
                        "attributes": {"OBJECTID": 1, "WETLAND_TYPE": "inside"},
                        "geometry": {"rings": [[[-104.499,40.331],[-104.495,40.331],[-104.495,40.335],[-104.499,40.335],[-104.499,40.331]]]},
                    },
                    {
                        "attributes": {"OBJECTID": 2, "WETLAND_TYPE": "bbox-only"},
                        "geometry": {"rings": [[[-104.481,40.349],[-104.4805,40.349],[-104.4805,40.3495],[-104.481,40.3495],[-104.481,40.349]]]},
                    },
                ], [{"features": [{}, {}], "exceededTransferLimit": False}])

        client = CandidateClient()
        provider = USFWSNWIProvider(client)
        aoi = {
            "id": "aoi-test",
            "geometry": {"type": "Polygon", "coordinates": [[
                [-104.5,40.33],[-104.49,40.33],[-104.49,40.34],[-104.5,40.34],[-104.5,40.33]
            ]]},
        }
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-nwi", "usfws-nwi", "query_geometry", {"aoi_id": "aoi-test"}, Path(tmp), aoi=aoi,
            ))
            self.assertEqual(result.metadata["candidate_feature_count"], 2)
            self.assertEqual(result.metadata["feature_count"], 1)
            geometry = client.calls[0][1]["geometry"]
            self.assertEqual(set(geometry), {"xmin", "ymin", "xmax", "ymax", "spatialReference"})
            self.assertIn("selected ArcGIS feature", result.message)
