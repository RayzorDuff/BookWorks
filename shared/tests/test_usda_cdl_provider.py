from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.usda_cdl import CroplandCROSImageClient, CropScapeClient, USDACDLProvider, wgs84_to_epsg5070


class FakeResponse:
    def __init__(self, body, content_type="application/json", url="https://example.test/result"):
        self.body = body if isinstance(body, bytes) else str(body).encode()
        self.status = 200
        self.url = url
        self.headers = Message(); self.headers["Content-Type"] = content_type
        self.closed = False
    def read(self): return self.body
    def geturl(self): return self.url
    def close(self): self.closed = True


class SequenceOpener:
    def __init__(self, responses): self.responses=list(responses); self.requests=[]
    def __call__(self, req, timeout):
        self.requests.append(req)
        if not self.responses: raise AssertionError("unexpected request")
        item=self.responses.pop(0)
        if isinstance(item, Exception): raise item
        return item


def square_aoi():
    return {
        "id":"aoi-test",
        "geometry":{"type":"Polygon","coordinates":[[
            [-104.50,40.33],[-104.49,40.33],[-104.49,40.34],[-104.50,40.34],[-104.50,40.33]
        ]]},
    }


class StubClient:
    def __init__(self): self.calls=[]
    def statistics(self, year, points):
        self.calls.append((year,points))
        return {
            "year":year,
            "rows":[
                {"value":1,"category":"Corn","count":10,"acreage":2.2,"color":"#FFD400"},
                {"value":24,"category":"Winter Wheat","count":4,"acreage":0.9,"color":"#A87000"},
            ],
            "response":{"rows":[]}, "response_url":"https://example.test/stats.json", "initial_content_type":"text/xml",
        }


class USDACDLProviderTests(unittest.TestCase):
    def test_projection_matches_known_epsg5070_coordinate(self):
        x,y=wgs84_to_epsg5070(-104.485,40.345)
        self.assertAlmostEqual(x,-713622.9252,places=2)
        self.assertAlmostEqual(y,1957509.1108,places=2)

    def test_xml_return_url_then_csv_rows(self):
        xml=b'<ns1:GetCDLStatResponse xmlns:ns1="http://cropscape.csiss.gmu.edu/CDLService/"><returnURL>https://example.test/stats.csv</returnURL></ns1:GetCDLStatResponse>'
        payload=b'Value,Count,Category,Color,Acreage\n1,12,Corn,#FFD400,2.67\n24,4,Winter Wheat,#A87000,0.89\n'
        opener=SequenceOpener([FakeResponse(xml,"text/xml"),FakeResponse(payload,"text/csv","https://example.test/stats.csv")])
        client=CropScapeClient(opener=opener)
        result=client.statistics(2025,[(-713622.9,1957509.1),(-713600.0,1957510.0),(-713610.0,1957520.0)])
        self.assertEqual(result["rows"][0]["value"],1)
        self.assertEqual(result["rows"][0]["count"],12)
        self.assertAlmostEqual(result["rows"][0]["acreage"],2.67)
        self.assertEqual(result["response_format"],"csv")
        self.assertEqual(len(opener.requests),2)
        self.assertEqual(opener.requests[0].get_method(),"POST")
        self.assertIn(b"year=2025",opener.requests[0].data)
        self.assertIn(b"format=csv",opener.requests[0].data)

    def test_statistics_url_json_ow_shape_remains_supported(self):
        xml=b'<GetCDLStatResponse><returnURL>https://example.test/stats.json</returnURL></GetCDLStatResponse>'
        payload=json.dumps({"ow":[["1","12","Corn","#FFD400","2.67"]]}).encode()
        opener=SequenceOpener([FakeResponse(xml,"text/xml"),FakeResponse(payload,"application/json","https://example.test/stats.json")])
        result=CropScapeClient(opener=opener).statistics(2025,[(-713622.9,1957509.1),(-713600.0,1957510.0),(-713610.0,1957520.0)])
        self.assertEqual(result["rows"],[{"value":1,"count":12,"category":"Corn","color":"#FFD400","acreage":2.67}])
        self.assertEqual(result["response_format"],"json")

    def test_query_geometry_archives_year_history(self):
        client=StubClient(); provider=USDACDLProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(AcquisitionRequest(
                "acq-cdl","usda-cdl","query_geometry",{"years":[2024,2025]},Path(tmp),aoi=square_aoi(),
            ))
            self.assertEqual(result.metadata["year_count"],2)
            self.assertEqual([c[0] for c in client.calls],[2024,2025])
            archived=json.loads(result.artifacts[0].read_text())
            self.assertEqual(archived["yearly_statistics"][0]["top_categories_by_reported_acreage"][0]["category"],"Corn")
            self.assertIn("not an official NASS acreage estimate", archived["limitations"][0])

    def test_dry_run_is_network_free(self):
        client=StubClient(); provider=USDACDLProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(AcquisitionRequest(
                "acq-cdl","usda-cdl","query_geometry",{"years":[2008,2025]},Path(tmp),True,aoi=square_aoi(),
            ))
            self.assertEqual(result.status,"completed")
            self.assertEqual(client.calls,[])
            self.assertEqual(result.metadata["years"],[2008,2025])

    def test_year_range_fails_closed(self):
        provider=USDACDLProvider(StubClient())
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError,"2008-2025"):
                provider.execute(AcquisitionRequest(
                    "acq-cdl","usda-cdl","query_geometry",{"years":[2007]},Path(tmp),True,aoi=square_aoi(),
                ))

    def test_polygon_holes_are_subtracted_from_outer_ring(self):
        aoi=square_aoi()
        aoi["geometry"]["coordinates"].append([
            [-104.498,40.332],[-104.497,40.332],[-104.497,40.333],[-104.498,40.333],[-104.498,40.332]
        ])

        class HoleClient:
            def __init__(self): self.calls=[]
            def statistics(self, year, points):
                self.calls.append((year, points))
                if len(self.calls) == 1:
                    rows=[
                        {"value":1,"category":"Corn","count":10,"acreage":2.2,"color":"#FFD400"},
                        {"value":24,"category":"Winter Wheat","count":4,"acreage":0.9,"color":"#A87000"},
                    ]
                else:
                    rows=[
                        {"value":1,"category":"Corn","count":2,"acreage":0.44,"color":"#FFD400"},
                        {"value":24,"category":"Winter Wheat","count":1,"acreage":0.22,"color":"#A87000"},
                    ]
                return {"year":year,"rows":rows,"response":{"rows":[]},"response_url":"https://example.test/stats.csv","initial_content_type":"text/xml"}

        client=HoleClient(); provider=USDACDLProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(AcquisitionRequest(
                "acq-cdl","usda-cdl","query_geometry",{"years":[2025]},Path(tmp),aoi=aoi,
            ))
            self.assertEqual(result.metadata["interior_hole_count"],1)
            self.assertEqual(result.metadata["polygon_ring_count"],2)
            self.assertEqual(len(client.calls),2)
            archived=json.loads(result.artifacts[0].read_text())
            rows={row["category"]:row for row in archived["yearly_statistics"][0]["rows"]}
            self.assertEqual(rows["Corn"]["count"],8)
            self.assertAlmostEqual(rows["Corn"]["acreage"],1.76)
            self.assertEqual(rows["Winter Wheat"]["count"],3)
            self.assertEqual(archived["yearly_statistics"][0]["parts"][1]["ring_role"],"hole")
            self.assertEqual(archived["yearly_statistics"][0]["parts"][1]["weight"],-1)


    def test_retryable_cropscape_failure_switches_entire_history_to_current_image_service(self):
        class FailingClient:
            def __init__(self): self.calls=[]
            def statistics(self, year, points):
                self.calls.append((year, points))
                raise ProviderError("CropScape returned HTTP 503", retryable=True)

        class ImageClient:
            def __init__(self): self.calls=[]
            def statistics(self, year, geometry):
                self.calls.append((year, geometry))
                return {
                    "year":year,
                    "rows":[{"value":1,"category":"Corn","count":20,"acreage":4.45,"color":"#FFD400"}],
                    "response":{"histograms":[]},
                    "response_url":"https://pdi.scinet.usda.gov/image/example",
                    "response_format":"arcgis-image-histogram",
                    "pixel_size_m":10 if year >= 2024 else 30,
                    "analysis_method":"croplandcros-image-service-polygon-histogram",
                }

        aoi=square_aoi()
        aoi["geometry"]["coordinates"].append([
            [-104.498,40.332],[-104.497,40.332],[-104.497,40.333],[-104.498,40.333],[-104.498,40.332]
        ])
        primary=FailingClient(); image=ImageClient(); provider=USDACDLProvider(primary,image)
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(AcquisitionRequest(
                "acq-cdl","usda-cdl","query_geometry",{"years":[2024,2025]},Path(tmp),aoi=aoi,
            ))
            self.assertEqual(result.status,"completed")
            self.assertEqual(len(primary.calls),1)
            self.assertEqual([call[0] for call in image.calls],[2024,2025])
            self.assertEqual(len(image.calls[0][1]["coordinates"]),2)
            archived=json.loads(result.artifacts[0].read_text())
            self.assertEqual(archived["yearly_statistics"][0]["analysis_method"],"croplandcros-image-service-polygon-histogram")
            self.assertIn("CropScape returned HTTP 503",archived["yearly_statistics"][0]["fallback_from"])

    def test_current_image_service_histogram_maps_classes_and_year(self):
        histogram={"statistics":[{"count":6}],"histograms":[{"size":3,"min":-0.5,"max":2.5,"counts":[0,4,2]}]}
        rat={"features":[
            {"attributes":{"Value":1,"Class_Names":"Corn","Red":255,"Green":211,"Blue":0}},
            {"attributes":{"Value":2,"Class_Names":"Cotton","Red":255,"Green":38,"Blue":38}},
        ]}
        opener=SequenceOpener([FakeResponse(json.dumps(histogram)),FakeResponse(json.dumps(rat))])
        client=CroplandCROSImageClient(opener=opener)
        result=client.statistics(2025,square_aoi()["geometry"])
        self.assertEqual(result["rows"][0]["category"],"Corn")
        self.assertEqual(result["rows"][0]["count"],4)
        self.assertEqual(result["rows"][1]["category"],"Cotton")
        self.assertEqual(result["pixel_size_m"],10)
        self.assertIn("computeStatisticsHistograms",opener.requests[0].full_url)
        self.assertIn("Year+%3D+2025",opener.requests[0].full_url)

    def test_current_image_service_falls_back_to_polygon_samples_when_histogram_is_empty(self):
        empty_histogram={"statistics":[],"histograms":[]}
        samples={"samples":[
            {"value":"1","rasterId":11,"resolution":10,"attributes":{"Year":2025}},
            {"value":"1","rasterId":11,"resolution":10,"attributes":{"Year":2025}},
            {"value":"24","rasterId":11,"resolution":10,"attributes":{"Year":2025}},
            {"value":"0","rasterId":11,"resolution":10,"attributes":{"Year":2025}},
        ]}
        rat={"features":[
            {"attributes":{"Value":1,"Class_Names":"Corn","Red":255,"Green":211,"Blue":0}},
            {"attributes":{"Value":24,"Class_Names":"Winter Wheat","Red":168,"Green":112,"Blue":0}},
        ]}
        opener=SequenceOpener([FakeResponse(json.dumps(empty_histogram)),FakeResponse(json.dumps(samples)),FakeResponse(json.dumps(rat))])
        client=CroplandCROSImageClient(opener=opener)
        result=client.statistics(2025,square_aoi()["geometry"])
        rows={row["category"]:row for row in result["rows"]}
        self.assertEqual(result["analysis_method"],"croplandcros-image-service-polygon-samples")
        self.assertEqual(result["response_format"],"arcgis-image-samples")
        self.assertEqual(result["classified_sample_count"],3)
        self.assertEqual(rows["Corn"]["count"],2)
        self.assertAlmostEqual(rows["Corn"]["sample_share"],2/3)
        self.assertGreater(rows["Corn"]["acreage"],rows["Winter Wheat"]["acreage"])
        self.assertIn("computeStatisticsHistograms",opener.requests[0].full_url)
        self.assertIn("getSamples",opener.requests[1].full_url)
        self.assertNotIn("renderingRule",opener.requests[0].full_url)

    def test_retryable_cropscape_http_error_is_retried_inside_client(self):
        error=HTTPError("https://example.test",503,"Unavailable",{},BytesIO(b"temporary"))
        xml=b'<GetCDLStatResponse><returnURL>https://example.test/stats.csv</returnURL></GetCDLStatResponse>'
        csv_body=b'Value,Count,Category,Color,Acreage\n1,12,Corn,#FFD400,2.67\n'
        opener=SequenceOpener([error,FakeResponse(xml,"text/xml"),FakeResponse(csv_body,"text/csv","https://example.test/stats.csv")])
        client=CropScapeClient(opener=opener,max_attempts=2,backoff_seconds=0,sleeper=lambda _: None)
        result=client.statistics(2025,[(-713622.9,1957509.1),(-713600.0,1957510.0),(-713610.0,1957520.0)])
        self.assertEqual(result["rows"][0]["count"],12)
        self.assertEqual(len(opener.requests),3)


if __name__ == "__main__": unittest.main()
