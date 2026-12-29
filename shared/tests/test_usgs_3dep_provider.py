from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError, URLError

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.usgs_3dep import USGS3DEPImageStatisticsClient, USGS3DEPProvider, USGSElevationPointClient


class FakeResponse:
    def __init__(self, payload, url="https://epqs.nationalmap.gov/v1/json"):
        self.body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.status = 200
        self.headers = Message(); self.headers["Content-Type"] = "application/json"
        self.url = url
        self.closed = False
    def read(self): return self.body
    def geturl(self): return self.url
    def close(self): self.closed = True


class SequenceOpener:
    def __init__(self, payloads): self.payloads=list(payloads); self.requests=[]
    def __call__(self, req, timeout):
        self.requests.append(req.full_url)
        if not self.payloads: raise AssertionError("unexpected request")
        payload=self.payloads.pop(0)
        if isinstance(payload, Exception): raise payload
        return FakeResponse(payload, req.full_url)


def square_aoi():
    return {
        "id": "aoi-test",
        "geometry": {"type":"Polygon","coordinates":[[
            [-104.50,40.33],[-104.49,40.33],[-104.49,40.34],[-104.50,40.34],[-104.50,40.33]
        ]]},
    }


class USGS3DEPProviderTests(unittest.TestCase):
    def test_query_geometry_archives_raw_samples_and_summary(self):
        payloads=[
            {"value":100,"rasterId":1,"resolution":1},
            {"value":101,"rasterId":1,"resolution":1},
            {"value":102,"rasterId":1,"resolution":1},
            {"value":103,"rasterId":1,"resolution":1},
        ]
        opener=SequenceOpener(payloads)
        provider=USGS3DEPProvider(USGSElevationPointClient(opener=opener))
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(AcquisitionRequest(
                "acq-3dep","usgs-3dep","query_geometry",{"aoi_id":"aoi-test","grid_size":2},Path(tmp),aoi=square_aoi(),
            ))
            self.assertEqual(result.metadata["sample_count"],4)
            summary=result.metadata["terrain_summary"]
            self.assertEqual(summary["elevation_meters"]["minimum"],100)
            self.assertEqual(summary["elevation_meters"]["maximum"],103)
            self.assertEqual(summary["elevation_meters"]["range"],3)
            self.assertGreater(summary["derived_adjacent_sample_slope_degrees"]["maximum"],0)
            archived=json.loads(result.artifacts[0].read_text())
            self.assertEqual(len(archived["samples"]),4)
            self.assertEqual(archived["samples"][0]["response"]["rasterId"],1)
            self.assertTrue(all("units=Meters" in url for url in opener.requests))
            self.assertTrue(all("includeDate=true" in url for url in opener.requests))


    def test_retryable_epqs_error_falls_back_to_current_image_service_samples(self):
        error=HTTPError("https://epqs.nationalmap.gov/v1/json",500,"Server Error",{},BytesIO(b'{"message":"Internal server error"}'))
        opener=SequenceOpener([error,{"samples":[{"value":"123.4","rasterId":7,"resolution":1,"attributes":{"AcquisitionDate":1234567890}}]}])
        client=USGSElevationPointClient(opener=opener)
        payload=client.elevation(-104.49,40.34)
        self.assertAlmostEqual(payload["value"],123.4)
        self.assertEqual(payload["rasterId"],7)
        self.assertTrue(payload["sourceEndpoint"].endswith("/getSamples"))
        self.assertEqual(len(opener.requests),2)
        self.assertIn("epqs.nationalmap.gov",opener.requests[0])
        self.assertIn("3DEPElevation/ImageServer/getSamples",opener.requests[1])


    def test_retryable_point_service_failure_falls_back_to_polygon_statistics(self):
        class FailingPointClient:
            def elevation(self, longitude, latitude):
                raise ProviderError("USGS EPQS returned HTTP 504", retryable=True)

        class ImageStatsClient:
            def __init__(self): self.calls=[]
            def statistics(self, geometry, *, pixel_size_m=10.0, rendering_rule=None):
                self.calls.append((geometry,pixel_size_m,rendering_rule))
                if rendering_rule == "Slope Degrees":
                    stats={"min":0.1,"max":3.2,"mean":1.4,"count":100}
                else:
                    stats={"min":100.0,"max":104.0,"mean":102.0,"count":100}
                return {"statistics":stats,"response":{"statistics":[stats]},"response_url":"https://elevation.example/stats","pixel_size_m":pixel_size_m,"rendering_rule":rendering_rule}

        image=ImageStatsClient(); provider=USGS3DEPProvider(FailingPointClient(),image)
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(AcquisitionRequest(
                "acq-3dep","usgs-3dep","query_geometry",{"aoi_id":"aoi-test","grid_size":5},Path(tmp),aoi=square_aoi(),
            ))
            self.assertEqual(result.status,"completed")
            self.assertEqual(result.metadata["analysis_method"],"3dep-image-service-polygon-statistics")
            self.assertEqual(result.metadata["sample_count"],100)
            self.assertEqual(result.metadata["terrain_summary"]["elevation_meters"]["range"],4.0)
            self.assertEqual(result.metadata["terrain_summary"]["derived_adjacent_sample_slope_degrees"]["maximum"],3.2)
            self.assertEqual([call[2] for call in image.calls],[None,"Slope Degrees"])
            archived=json.loads(result.artifacts[0].read_text())
            self.assertEqual(archived["query"]["sample_method"],"exact AOI polygon statistics from the current 3DEP ImageServer at 10 m analysis resolution")

    def test_non_json_point_response_is_retryable(self):
        opener=SequenceOpener([b"<html>gateway timeout</html>", b"<html>gateway timeout</html>"])
        client=USGSElevationPointClient(opener=opener)
        with self.assertRaises(ProviderError) as raised:
            client.elevation(-104.49,40.34)
        self.assertTrue(raised.exception.retryable)

    def test_dry_run_is_network_free(self):
        opener=SequenceOpener([])
        provider=USGS3DEPProvider(USGSElevationPointClient(opener=opener))
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(AcquisitionRequest(
                "acq-3dep","usgs-3dep","query_geometry",{"aoi_id":"aoi-test","grid_size":3},Path(tmp),True,aoi=square_aoi(),
            ))
            self.assertEqual(result.status,"completed")
            self.assertEqual(result.metadata["planned_sample_count"],9)
            self.assertEqual(opener.requests,[])

    def test_query_point_requires_numeric_value(self):
        opener=SequenceOpener([{"value":"not-a-number"}])
        provider=USGS3DEPProvider(USGSElevationPointClient(opener=opener))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError,"numeric elevation"):
                provider.execute(AcquisitionRequest(
                    "acq-point","usgs-3dep","query_point",{"point":[-104.49,40.34]},Path(tmp)
                ))

    def test_http_error_is_classified_and_closed(self):
        error_body=BytesIO(b'{"message":"temporary upstream"}')
        def fail(req,timeout): raise HTTPError(req.full_url,503,"Unavailable",{},error_body)
        client=USGSElevationPointClient(opener=fail)
        with self.assertRaises(ProviderError) as raised:
            client.elevation(-104.49,40.34)
        self.assertTrue(raised.exception.retryable)
        self.assertTrue(error_body.closed)

    def test_network_error_is_retryable(self):
        def fail(req,timeout): raise URLError("temporary")
        client=USGSElevationPointClient(opener=fail)
        with self.assertRaises(ProviderError) as raised:
            client.elevation(-104.49,40.34)
        self.assertTrue(raised.exception.retryable)

    def test_grid_size_is_bounded(self):
        provider=USGS3DEPProvider(USGSElevationPointClient(opener=SequenceOpener([])))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError,"between 2 and 15"):
                provider.execute(AcquisitionRequest(
                    "acq-3dep","usgs-3dep","query_geometry",{"aoi_id":"aoi-test","grid_size":20},Path(tmp),True,aoi=square_aoi(),
                ))


if __name__ == "__main__": unittest.main()
