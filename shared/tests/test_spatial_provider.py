from email.message import Message
import json
from pathlib import Path
import tempfile
import unittest

from shared.providers.arcgis_rest import ArcGISFeatureServiceProvider, ArcGISRESTClient
from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.spatial import geojson_to_wkt, geometry_bounds, geometry_sha256, point_in_geojson_geometry, validate_geojson_geometry


class FakeResponse:
    def __init__(self, payload, url="https://example.test/FeatureServer/0/query"):
        self.body = json.dumps(payload).encode()
        self.status = 200
        self.headers = Message()
        self.headers["Content-Type"] = "application/json"
        self.url = url

    def read(self): return self.body
    def geturl(self): return self.url
    def close(self): pass


class SequenceOpener:
    def __init__(self, payloads): self.payloads = list(payloads); self.requests = []
    def __call__(self, req, timeout):
        self.requests.append(req.full_url)
        if not self.payloads: raise AssertionError("unexpected request")
        return FakeResponse(self.payloads.pop(0), req.full_url)


class SpatialProviderTests(unittest.TestCase):
    def test_geometry_validation_and_checksum_are_deterministic(self):
        geom = {"type": "Polygon", "coordinates": [[[0,0],[2,0],[2,1],[0,1],[0,0]]]}
        self.assertEqual(geometry_bounds(geom), (0.0, 0.0, 2.0, 1.0))
        self.assertEqual(geometry_sha256(geom), geometry_sha256(dict(reversed(list(geom.items())))))
        with self.assertRaises(ProviderError):
            validate_geojson_geometry({"type": "Polygon", "coordinates": [[[0,0],[1,0],[0,1]]]})

    def test_point_in_geometry_handles_polygon_holes_and_multipolygons(self):
        polygon = {
            "type": "Polygon",
            "coordinates": [
                [[0,0],[4,0],[4,4],[0,4],[0,0]],
                [[1,1],[2,1],[2,2],[1,2],[1,1]],
            ],
        }
        self.assertTrue(point_in_geojson_geometry(3, 3, polygon))
        self.assertFalse(point_in_geojson_geometry(1.5, 1.5, polygon))
        self.assertFalse(point_in_geojson_geometry(5, 5, polygon))
        multi = {"type": "MultiPolygon", "coordinates": [polygon["coordinates"], [[[10,10],[11,10],[11,11],[10,11],[10,10]]]]}
        self.assertTrue(point_in_geojson_geometry(10.5, 10.5, multi))

    def test_geojson_to_wkt_preserves_polygon_holes_and_multipolygons(self):
        polygon = {
            "type": "Polygon",
            "coordinates": [
                [[0,0],[4,0],[4,4],[0,4],[0,0]],
                [[1,1],[2,1],[2,2],[1,2],[1,1]],
            ],
        }
        self.assertEqual(
            geojson_to_wkt(polygon),
            "POLYGON((0 0,4 0,4 4,0 4,0 0),(1 1,2 1,2 2,1 2,1 1))",
        )
        multi = {"type": "MultiPolygon", "coordinates": [polygon["coordinates"], [[[10,10],[11,10],[11,11],[10,11],[10,10]]]]}
        self.assertTrue(geojson_to_wkt(multi).startswith("MULTIPOLYGON("))

    def test_arcgis_client_paginates(self):
        opener = SequenceOpener([
            {"features": [{"attributes": {"OBJECTID": 1}}], "exceededTransferLimit": True},
            {"features": [{"attributes": {"OBJECTID": 2}}], "exceededTransferLimit": False},
        ])
        features, pages = ArcGISRESTClient(opener=opener).query_features(
            "https://example.test/FeatureServer/0", page_size=1
        )
        self.assertEqual([f["attributes"]["OBJECTID"] for f in features], [1, 2])
        self.assertEqual(len(pages), 2)
        self.assertIn("resultOffset=1", opener.requests[1])

    def test_arcgis_client_can_disable_pagination_for_legacy_mapserver(self):
        opener = SequenceOpener([{
            "features": [{"attributes": {"FID": 1}}],
            "exceededTransferLimit": False,
        }])
        features, pages = ArcGISRESTClient(opener=opener).query_features(
            "https://example.test/MapServer/28", paginate=False
        )
        self.assertEqual(features[0]["attributes"]["FID"], 1)
        self.assertEqual(len(pages), 1)
        self.assertNotIn("resultOffset", opener.requests[0])
        self.assertNotIn("resultRecordCount", opener.requests[0])

    def test_arcgis_client_non_paginated_query_fails_closed_on_transfer_limit(self):
        opener = SequenceOpener([{
            "features": [{"attributes": {"FID": 1}}],
            "exceededTransferLimit": True,
        }])
        with self.assertRaises(ProviderError):
            ArcGISRESTClient(opener=opener).query_features(
                "https://example.test/MapServer/28", paginate=False
            )

    def test_aoi_geometry_query_uses_polygon_not_only_bounds(self):
        opener = SequenceOpener([{"features": [], "exceededTransferLimit": False}])
        client = ArcGISRESTClient(opener=opener)
        provider = ArcGISFeatureServiceProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            aoi = {
                "id": "aoi-input",
                "geometry": {"type": "Polygon", "coordinates": [[[0,0],[2,0],[2,1],[0,1],[0,0]]]},
            }
            provider.execute(AcquisitionRequest(
                "acq-aoi-query", "arcgis-rest", "query_geometry",
                {"layer_url": "https://example.test/FeatureServer/0", "aoi_id": "aoi-input"},
                Path(tmp), aoi=aoi,
            ))
            self.assertIn("geometryType=esriGeometryPolygon", opener.requests[0])

    def test_radius_query_passes_distance_and_units(self):
        opener = SequenceOpener([{"features": [], "exceededTransferLimit": False}])
        provider = ArcGISFeatureServiceProvider(ArcGISRESTClient(opener=opener))
        with tempfile.TemporaryDirectory() as tmp:
            provider.execute(AcquisitionRequest(
                "acq-radius", "arcgis-rest", "query_radius",
                {"layer_url": "https://example.test/FeatureServer/0", "point": [-104.7,40.3], "radius": 2, "units": "miles"},
                Path(tmp),
            ))
            self.assertIn("distance=2.0", opener.requests[0])
            self.assertIn("units=esriSRUnit_StatuteMile", opener.requests[0])

    def test_generic_provider_archives_features_and_emits_aoi(self):
        opener = SequenceOpener([{
            "features": [{
                "attributes": {"OBJECTID": 7},
                "geometry": {"rings": [[[0,0],[2,0],[2,1],[0,1],[0,0]]]},
            }],
            "exceededTransferLimit": False,
        }])
        provider = ArcGISFeatureServiceProvider(ArcGISRESTClient(opener=opener))
        with tempfile.TemporaryDirectory() as tmp:
            req = AcquisitionRequest(
                "acq-spatial-test", "arcgis-rest", "query_bbox",
                {
                    "layer_url": "https://example.test/FeatureServer/0",
                    "bbox": [-105, 40, -104, 41],
                    "create_aoi": True,
                    "aoi_id": "aoi-test-parcel",
                    "aoi_title": "Test parcel",
                },
                Path(tmp),
            )
            result = provider.execute(req)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.metadata["feature_count"], 1)
            self.assertEqual(len(result.artifacts), 1)
            self.assertEqual(result.aois[0]["id"], "aoi-test-parcel")
            self.assertEqual(result.aois[0]["geometry"]["type"], "Polygon")

    def test_dry_run_does_not_query_service(self):
        opener = SequenceOpener([])
        provider = ArcGISFeatureServiceProvider(ArcGISRESTClient(opener=opener))
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-spatial-test", "arcgis-rest", "query_bbox",
                {"layer_url": "https://example.test/FeatureServer/0", "bbox": [-105,40,-104,41]},
                Path(tmp), True,
            ))
            self.assertEqual(result.status, "completed")
            self.assertEqual(opener.requests, [])
            self.assertFalse(any(Path(tmp).rglob("*")))

    def test_dry_run_with_item_id_does_not_resolve_item(self):
        opener = SequenceOpener([])
        provider = ArcGISFeatureServiceProvider(ArcGISRESTClient(opener=opener))
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(AcquisitionRequest(
                "acq-item-dry-run", "arcgis-rest", "query_bbox",
                {"item_id": "abc123", "layer": 4, "bbox": [-105,40,-104,41]},
                Path(tmp), True,
            ))
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.metadata["item_id"], "abc123")
            self.assertEqual(result.metadata["layer"], 4)
            self.assertEqual(opener.requests, [])
            self.assertFalse(any(Path(tmp).rglob("*")))


if __name__ == "__main__":
    unittest.main()

class SpatialPolygonIntersectionTests(unittest.TestCase):
    def test_esri_polygon_intersection_detects_crossing_and_containment(self):
        from shared.providers.spatial import esri_feature_intersects_geojson
        aoi = {"type": "Polygon", "coordinates": [[[0,0],[4,0],[4,4],[0,4],[0,0]]]}
        crossing = {"rings": [[[3,3],[5,3],[5,5],[3,5],[3,3]]]}
        containing = {"rings": [[[-1,-1],[5,-1],[5,5],[-1,5],[-1,-1]]]}
        outside = {"rings": [[[5,5],[6,5],[6,6],[5,6],[5,5]]]}
        self.assertTrue(esri_feature_intersects_geojson(crossing, aoi))
        self.assertTrue(esri_feature_intersects_geojson(containing, aoi))
        self.assertFalse(esri_feature_intersects_geojson(outside, aoi))

    def test_esri_polygon_hole_excludes_aoi_fully_inside_hole(self):
        from shared.providers.spatial import esri_feature_intersects_geojson
        aoi = {"type": "Polygon", "coordinates": [[[2,2],[3,2],[3,3],[2,3],[2,2]]]}
        feature = {"rings": [
            [[0,0],[5,0],[5,5],[0,5],[0,0]],
            [[1,1],[4,1],[4,4],[1,4],[1,1]],
        ]}
        self.assertFalse(esri_feature_intersects_geojson(feature, aoi))

class SpatialPolylineIntersectionTests(unittest.TestCase):
    def test_esri_polyline_intersection_supports_crossing_and_outside_paths(self):
        from shared.providers.spatial import esri_feature_intersects_geojson
        aoi={"type":"Polygon","coordinates":[[[-104.5,40.33],[-104.49,40.33],[-104.49,40.34],[-104.5,40.34],[-104.5,40.33]]]}
        crossing={"paths":[[[-104.501,40.335],[-104.495,40.335],[-104.489,40.335]]]}
        outside={"paths":[[[-104.48,40.35],[-104.47,40.35]]]}
        self.assertTrue(esri_feature_intersects_geojson(crossing,aoi))
        self.assertFalse(esri_feature_intersects_geojson(outside,aoi))
