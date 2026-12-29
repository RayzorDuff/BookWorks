from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.valhalla import (
    HereIsolineClient,
    OpenRouteServiceIsochroneClient,
    OSRMRadialIsochroneClient,
    ValhallaClient,
    ValhallaProvider,
    decode_flexible_polyline,
    load_local_api_keys,
)


class _Response:
    status = 200
    def __init__(self, payload: dict):
        self._payload = json.dumps(payload).encode("utf-8")
    def read(self):
        return self._payload
    def geturl(self):
        return "https://valhalla1.openstreetmap.de/isochrone"
    def close(self):
        pass


class _FallbackClient:
    def __init__(self):
        self.called = False
    def isochrone(self, lat, lon, contours):
        self.called = True
        response = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {"contour": minute, "source": "osrm-radial-fallback"}, "geometry": {"type": "Polygon", "coordinates": [[[-104.9, 40.3], [-104.8, 40.3], [-104.9, 40.3]]]}}
                for minute in contours
            ],
        }
        return response, "https://router.project-osrm.org/table/v1/driving", {"provider": "OSRM", "method": "radial-sampled-road-network"}


class ValhallaProviderTests(unittest.TestCase):
    def request(self, root: Path, **parameters):
        defaults = {
            "lat": 40.329287,
            "lon": -104.906743,
            "contours_minutes": [10, 15, 20],
            "costing": "auto",
            "polygons": True,
        }
        defaults.update(parameters)
        return AcquisitionRequest(
            job_id="acq-test-valhalla",
            provider="valhalla",
            operation="isochrone",
            parameters=defaults,
            archive_root=root,
        )

    def test_dry_run_is_network_free(self):
        def fail(*args, **kwargs):
            raise AssertionError("network should not be used")
        provider = ValhallaProvider(ValhallaClient(opener=fail), environ={}, local_api_keys={})
        with tempfile.TemporaryDirectory() as tmp:
            request = self.request(Path(tmp))
            object.__setattr__(request, "dry_run", True)
            result = provider.execute(request)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.metadata["contours_minutes"], [10, 15, 20])

    def test_archives_geojson_response_and_client_header(self):
        seen = {}
        response_payload = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {"contour": 10}, "geometry": {"type": "Polygon", "coordinates": [[[-104.9, 40.3], [-104.8, 40.3], [-104.9, 40.3]]]}}
            ],
        }
        def opener(req, timeout=0):
            seen["client"] = req.headers.get("X-client-id")
            seen["body"] = json.loads(req.data.decode("utf-8"))
            return _Response(response_payload)
        provider = ValhallaProvider(ValhallaClient(opener=opener), environ={}, local_api_keys={})
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(self.request(Path(tmp)))
            archived = json.loads(result.artifacts[0].read_text())
        self.assertEqual(result.status, "completed")
        self.assertEqual(seen["client"], "bookworks-property-research")
        self.assertEqual([c["time"] for c in seen["body"]["contours"]], [10, 15, 20])
        self.assertEqual(archived["response"]["type"], "FeatureCollection")


    def test_retries_transient_timeout_before_success(self):
        calls = {"count": 0}
        response_payload = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {"contour": 10}, "geometry": {"type": "Polygon", "coordinates": [[[-104.9, 40.3], [-104.8, 40.3], [-104.9, 40.3]]]}}
            ],
        }
        def opener(req, timeout=0):
            calls["count"] += 1
            if calls["count"] < 3:
                raise TimeoutError("timed out")
            return _Response(response_payload)
        provider = ValhallaProvider(ValhallaClient(opener=opener, timeout=1, attempts=3, retry_delay=0), environ={}, local_api_keys={})
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(self.request(Path(tmp)))
        self.assertEqual(result.status, "completed")
        self.assertEqual(calls["count"], 3)

    def test_uses_osrm_fallback_after_retryable_valhalla_failure(self):
        def fail(req, timeout=0):
            raise TimeoutError("timed out")
        fallback = _FallbackClient()
        provider = ValhallaProvider(
            ValhallaClient(opener=fail, timeout=1, attempts=1, retry_delay=0),
            fallback_client=fallback,
            environ={},
            local_api_keys={},
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(self.request(Path(tmp)))
            archived = json.loads(result.artifacts[0].read_text())
        self.assertEqual(result.status, "completed")
        self.assertTrue(fallback.called)
        self.assertTrue(result.metadata["fallback_used"])
        self.assertEqual(result.metadata["routing_engine"], "OSRM")
        self.assertEqual(archived["source"]["provider"], "OSRM")
        self.assertEqual(archived["response"]["type"], "FeatureCollection")

    def test_osrm_radial_client_builds_geojson_contours_from_table_durations(self):
        calls = {"count": 0}
        class TableResponse:
            status = 200
            def read(self):
                # Four bearings x two radii. The first radius is reachable at 10 minutes;
                # the second is reachable only at 20 minutes.
                return json.dumps({"code": "Ok", "durations": [[300.0, 900.0, 300.0, 900.0, 300.0, 900.0, 300.0, 900.0]]}).encode("utf-8")
            def close(self):
                pass
        def opener(req, timeout=0):
            calls["count"] += 1
            return TableResponse()
        client = OSRMRadialIsochroneClient(
            opener=opener,
            bearings=4,
            radii_miles=(1.0, 2.0),
            batch_size=20,
            request_delay=0,
        )
        response, endpoint, metadata = client.isochrone(40.34, -104.92, [10, 20])
        self.assertEqual(response["type"], "FeatureCollection")
        self.assertEqual([f["properties"]["contour"] for f in response["features"]], [10, 20])
        self.assertTrue(all(f["geometry"]["type"] == "Polygon" for f in response["features"]))
        self.assertEqual(metadata["method"], "radial-sampled-road-network")
        self.assertEqual(calls["count"], 1)


    def test_decodes_here_flexible_polyline_reference_example(self):
        points = decode_flexible_polyline("BFoz5xJ67i1B1B7PzIhaxL7Y")
        self.assertEqual(points[0], (50.10228, 8.69821))
        self.assertEqual(points[-1], (50.09878, 8.68752))

    def test_here_isoline_client_normalizes_flexible_polyline_to_geojson(self):
        payload = {
            "isolines": [{
                "range": {"type": "time", "value": 600},
                "polygons": [{"outer": "BFoz5xJ67i1B1B7PzIhaxL7Y"}],
            }]
        }
        client = HereIsolineClient(opener=lambda req, timeout=0: _Response(payload))
        response, endpoint, metadata = client.isochrone("secret", 40.34, -104.92, [10])
        self.assertEqual(response["type"], "FeatureCollection")
        self.assertEqual(response["features"][0]["properties"]["contour"], 10)
        self.assertEqual(response["features"][0]["geometry"]["type"], "Polygon")
        self.assertEqual(metadata["method"], "native-quality-isoline-planning-mode")
        self.assertNotIn("secret", endpoint)

    def test_openrouteservice_client_normalizes_native_geojson(self):
        payload = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {"value": 600.0},
                "geometry": {"type": "Polygon", "coordinates": [[[-104.9, 40.3], [-104.8, 40.3], [-104.9, 40.3]]]},
            }],
        }
        client = OpenRouteServiceIsochroneClient(opener=lambda req, timeout=0: _Response(payload))
        response, _, metadata = client.isochrone("secret", 40.34, -104.92, [10])
        self.assertEqual(response["features"][0]["properties"]["contour"], 10)
        self.assertEqual(metadata["method"], "native-isochrone")

    def test_prefers_here_when_key_is_configured(self):
        class HereStub:
            def __init__(self): self.called = False
            def isochrone(self, api_key, lat, lon, contours):
                self.called = True
                return ({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"contour": 10}, "geometry": {"type": "Polygon", "coordinates": [[[-104.9, 40.3], [-104.8, 40.3], [-104.9, 40.3]]]}}]}, "https://isoline.router.hereapi.com/v8/isolines", {"provider": "HERE"})
        def valhalla_fail(*args, **kwargs):
            raise AssertionError("Valhalla should not be called when HERE succeeds")
        here = HereStub()
        provider = ValhallaProvider(
            client=ValhallaClient(opener=valhalla_fail),
            here_client=here,
            environ={"HERE_API_KEY": "secret"},
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(self.request(Path(tmp), contours_minutes=[10]))
            archived = json.loads(result.artifacts[0].read_text())
        self.assertTrue(here.called)
        self.assertEqual(result.metadata["routing_engine"], "HERE")
        self.assertEqual(result.metadata["routing_tier"], "commercial-quality-native")
        self.assertNotIn("secret", json.dumps(archived))

    def test_falls_from_here_to_openrouteservice_before_public_engines(self):
        class HereFail:
            def isochrone(self, api_key, lat, lon, contours):
                raise ProviderError("HERE unavailable", retryable=True)
        class OrsStub:
            def __init__(self): self.called = False
            def isochrone(self, api_key, lat, lon, contours):
                self.called = True
                return ({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"contour": 10}, "geometry": {"type": "Polygon", "coordinates": [[[-104.9, 40.3], [-104.8, 40.3], [-104.9, 40.3]]]}}]}, "https://api.openrouteservice.org/v2/isochrones/driving-car", {"provider": "openrouteservice"})
        def valhalla_fail(*args, **kwargs):
            raise AssertionError("Valhalla should not be called when openrouteservice succeeds")
        ors = OrsStub()
        provider = ValhallaProvider(
            client=ValhallaClient(opener=valhalla_fail),
            here_client=HereFail(),
            ors_client=ors,
            environ={"HERE_API_KEY": "here-secret", "OPENROUTESERVICE_API_KEY": "ors-secret"},
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(self.request(Path(tmp), contours_minutes=[10]))
        self.assertTrue(ors.called)
        self.assertEqual(result.metadata["routing_engine"], "openrouteservice")
        self.assertTrue(result.metadata["fallback_used"])

    def test_loads_openrouteservice_key_from_local_bookworks_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / ".bookworks.local.yml"
            config.write_text(
                "api_keys:\n  OPENROUTESERVICE_API_KEY: local-secret\n",
                encoding="utf-8",
            )
            keys = load_local_api_keys(config)
        self.assertEqual(keys["OPENROUTESERVICE_API_KEY"], "local-secret")

    def test_environment_key_overrides_local_bookworks_key(self):
        provider = ValhallaProvider(
            environ={"OPENROUTESERVICE_API_KEY": "env-secret"},
            local_api_keys={"OPENROUTESERVICE_API_KEY": "local-secret"},
        )
        self.assertEqual(provider._credential("OPENROUTESERVICE_API_KEY"), "env-secret")

    def test_rejects_more_than_four_contours(self):
        with tempfile.TemporaryDirectory() as tmp:
            request = self.request(Path(tmp), contours_minutes=[5, 10, 15, 20, 25])
            with self.assertRaises(ProviderError):
                ValhallaProvider(environ={}).execute(request)


if __name__ == "__main__":
    unittest.main()
