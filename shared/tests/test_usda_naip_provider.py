from pathlib import Path
import json
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse

from shared.providers.arcgis_rest import ArcGISRESTClient
from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.usda_naip import NAIP_IMAGE_SERVICE, USDANAIPProvider


class RecordingClient(ArcGISRESTClient):
    def __init__(self, identifications=None):
        self.identifications = list(identifications or [])
        self.identify_calls = []
        self.descriptions = []

    def identify_image(self, image_service_url, **kwargs):
        self.identify_calls.append((image_service_url, kwargs))
        if self.identifications:
            return self.identifications[min(len(self.identify_calls) - 1, len(self.identifications) - 1)]
        return {"catalogItems": {"features": []}}

    def describe_layer(self, layer_url):
        self.descriptions.append(layer_url)
        return {"name": "conus_naip", "fields": []}


class FakeResponse:
    status = 200

    def __init__(self, payload, url):
        self._body = json.dumps(payload).encode("utf-8")
        self._url = url

    def read(self):
        return self._body

    def geturl(self):
        return self._url

    def close(self):
        pass


def square_aoi():
    return {
        "id": "aoi-test",
        "geometry": {"type": "Polygon", "coordinates": [[
            [-104.50, 40.33], [-104.49, 40.33], [-104.49, 40.34],
            [-104.50, 40.34], [-104.50, 40.33],
        ]]},
    }


def identify_payload():
    return {
        "catalogItems": {
            "features": [
                {"attributes": {
                    "OBJECTID": 7, "Name": "co_2023_a", "Category": 1, "year_ts": 2023,
                    "ST": "CO", "QQNAME": "tile-a", "QQDATE": 1690848000000,
                    "iDate_ts": 1690848000000,
                }},
                {"attributes": {
                    "OBJECTID": 99, "Name": "Ov_i33_overview", "Category": 2,
                    "year_ts": None, "ST": None, "QQNAME": None, "QQDATE": None,
                    "iDate_ts": None,
                }},
            ],
        },
    }


class USDANAIPProviderTests(unittest.TestCase):
    def test_query_uses_identify_and_filters_primary_rasters_locally(self):
        client = RecordingClient([identify_payload()])
        provider = USDANAIPProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-naip", "usda-naip", "query_geometry",
                {"aoi_id": "aoi-test"}, Path(tmp), aoi=square_aoi(),
            ))
            self.assertEqual(result.status, "completed")
            self.assertEqual(len(client.identify_calls), 25)
            self.assertEqual(client.identify_calls[0][0], NAIP_IMAGE_SERVICE)
            kwargs = client.identify_calls[0][1]
            self.assertEqual(kwargs["geometry_type"], "esriGeometryPoint")
            self.assertTrue(kwargs["return_catalog_items"])
            self.assertFalse(kwargs["return_geometry"])
            self.assertFalse(kwargs["return_pixel_values"])
            self.assertNotIn("mosaic_rule", kwargs)
            self.assertEqual(result.metadata["identify_count"], 25)
            self.assertEqual(result.metadata["raster_count"], 1)
            self.assertEqual(result.metadata["provenance"]["year_ts"], [2023])
            payload = json.loads(result.artifacts[0].read_text())
            self.assertEqual(len(payload["raster_items"]), 1)
            self.assertEqual(payload["raster_items"][0]["attributes"]["Category"], 1)
            self.assertEqual(
                payload["query"]["primary_raster_filter"],
                "Category == 1 and Name not prefixed Ov_ applied locally to returned catalogItems",
            )

    def test_no_primary_catalog_items_is_partial_not_false_success(self):
        provider = USDANAIPProvider(RecordingClient([{
            "catalogItems": {"features": [
                {"attributes": {"OBJECTID": 99, "Name": "Ov_i33", "Category": 2}}
            ]},
        }]))
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-naip", "usda-naip", "query_geometry", {}, Path(tmp), aoi=square_aoi(),
            ))
            self.assertEqual(result.status, "partial")
            self.assertEqual(result.metadata["raster_count"], 0)
            self.assertIn("Category=1", result.message)


    def test_category_one_overviews_without_acquisition_provenance_are_partial(self):
        provider = USDANAIPProvider(RecordingClient([{
            "catalogItems": {"features": [
                {"attributes": {
                    "OBJECTID": 248599, "Name": "Ov_i33_L01_R00000004_C00000002",
                    "Category": 1, "year_ts": None, "QQNAME": None,
                    "QQDATE": None, "iDate_ts": None,
                }},
            ]},
        }]))
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-naip", "usda-naip", "query_geometry", {}, Path(tmp), aoi=square_aoi(),
            ))
            self.assertEqual(result.status, "partial")
            self.assertEqual(result.metadata["raster_count"], 0)
            self.assertIn("non-overview", result.message)
            payload = json.loads(result.artifacts[0].read_text())
            self.assertEqual(payload["raster_items"], [])
            self.assertEqual(payload["provenance"]["year_ts"], [])

    def test_non_overview_name_without_acquisition_fields_is_partial(self):
        provider = USDANAIPProvider(RecordingClient([{
            "catalogItems": {"features": [
                {"attributes": {
                    "OBJECTID": 7, "Name": "co_source_without_dates",
                    "Category": 1, "year_ts": None, "QQNAME": None,
                    "QQDATE": None, "iDate_ts": None,
                }},
            ]},
        }]))
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-naip", "usda-naip", "query_geometry", {}, Path(tmp), aoi=square_aoi(),
            ))
            self.assertEqual(result.status, "partial")
            self.assertEqual(result.metadata["raster_count"], 1)
            self.assertIn("acquisition provenance fields were empty", result.message)

    def test_grid_points_are_inside_aoi_and_compact(self):
        points = USDANAIPProvider._sample_points(square_aoi()["geometry"], 5)
        self.assertEqual(len(points), 25)
        self.assertTrue(all(-104.50 < p[0] < -104.49 and 40.33 < p[1] < 40.34 for p in points))

    def test_override_is_rejected(self):
        provider = USDANAIPProvider(RecordingClient())
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError, "fixed official USDA NAIP"):
                provider.execute(AcquisitionRequest(
                    "acq-naip", "usda-naip", "query_geometry",
                    {"layer_url": "https://example.com/ImageServer"}, Path(tmp), True, aoi=square_aoi(),
                ))

    def test_dry_run_is_network_free(self):
        client = RecordingClient()
        provider = USDANAIPProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-naip", "usda-naip", "query_geometry", {}, Path(tmp), True, aoi=square_aoi(),
            ))
            self.assertEqual(result.status, "completed")
            self.assertEqual(client.identify_calls, [])
            self.assertIn("Would identify", result.message)

    def test_arcgis_identify_serializes_documented_point_parameters(self):
        captured = {}

        def opener(req, timeout=None):
            captured["url"] = req.full_url
            return FakeResponse({"catalogItems": {"features": []}}, req.full_url)

        client = ArcGISRESTClient(opener=opener)
        client.identify_image(
            NAIP_IMAGE_SERVICE,
            geometry={"x": -104.485, "y": 40.345, "spatialReference": {"wkid": 4326}},
            geometry_type="esriGeometryPoint",
            return_geometry=False,
            return_catalog_items=True,
            return_pixel_values=False,
            max_item_count=100,
        )
        params = parse_qs(urlparse(captured["url"]).query)
        self.assertEqual(params["geometryType"], ["esriGeometryPoint"])
        self.assertEqual(params["returnGeometry"], ["false"])
        self.assertEqual(params["returnCatalogItems"], ["true"])
        self.assertEqual(params["returnPixelValues"], ["false"])
        self.assertEqual(params["maxItemCount"], ["100"])
        self.assertNotIn("mosaicRule", params)
        geometry = json.loads(params["geometry"][0])
        self.assertEqual(geometry["spatialReference"]["wkid"], 4326)


if __name__ == "__main__":
    unittest.main()
