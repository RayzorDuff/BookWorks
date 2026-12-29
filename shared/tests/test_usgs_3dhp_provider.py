from pathlib import Path
import tempfile
import unittest

from shared.providers.arcgis_rest import ArcGISRESTClient
from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.usgs_3dhp import USGS3DHPProvider


class RecordingClient(ArcGISRESTClient):
    def __init__(self, features=None):
        self.features=features or []
        self.calls=[]
        self.descriptions=[]
    def query_features(self, layer_url, **kwargs):
        self.calls.append((layer_url,kwargs))
        return self.features,[{"features":self.features,"exceededTransferLimit":False}]
    def describe_layer(self, layer_url):
        self.descriptions.append(layer_url)
        return {"name":"fixture","geometryType":"esriGeometryPolyline"}


def square_aoi():
    return {
        "id":"aoi-test",
        "geometry":{"type":"Polygon","coordinates":[[
            [-104.50,40.33],[-104.49,40.33],[-104.49,40.34],[-104.50,40.34],[-104.50,40.33]
        ]]},
    }


class USGS3DHPProviderTests(unittest.TestCase):
    def test_flowline_query_clips_paths_to_exact_aoi(self):
        features=[
            {"attributes":{"id3dhp":"inside","featuretypelabel":"Canal"},"geometry":{"paths":[[[-104.501,40.335],[-104.495,40.335],[-104.489,40.335]]]}},
            {"attributes":{"id3dhp":"outside","featuretypelabel":"Canal"},"geometry":{"paths":[[[-104.48,40.35],[-104.47,40.35]]]}},
        ]
        client=RecordingClient(features)
        provider=USGS3DHPProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(AcquisitionRequest(
                "acq-3dhp-flow","usgs-3dhp","query_geometry",{"aoi_id":"aoi-test","dataset":"flowlines"},Path(tmp),aoi=square_aoi(),
            ))
            self.assertEqual(result.metadata["candidate_feature_count"],2)
            self.assertEqual(result.metadata["feature_count"],1)
            self.assertEqual(result.metadata["dataset"],"flowlines")
            self.assertTrue(client.calls[0][0].endswith("/50"))
            geometry=client.calls[0][1]["geometry"]
            self.assertEqual(set(geometry),{"xmin","ymin","xmax","ymax","spatialReference"})

    def test_waterbody_and_catchment_layers_are_fixed(self):
        for dataset,layer in (("waterbodies","60"),("catchments","80")):
            client=RecordingClient([])
            provider=USGS3DHPProvider(client)
            with tempfile.TemporaryDirectory() as tmp:
                provider.execute(AcquisitionRequest(
                    f"acq-{dataset}","usgs-3dhp","query_geometry",{"aoi_id":"aoi-test","dataset":dataset},Path(tmp),aoi=square_aoi(),
                ))
                self.assertTrue(client.calls[0][0].endswith("/"+layer))

    def test_unknown_dataset_fails_closed(self):
        provider=USGS3DHPProvider(RecordingClient())
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError,"flowlines\\|waterbodies\\|catchments"):
                provider.execute(AcquisitionRequest(
                    "acq-bad","usgs-3dhp","query_geometry",{"aoi_id":"aoi-test","dataset":"ditches"},Path(tmp),aoi=square_aoi(),
                ))

    def test_layer_override_is_rejected(self):
        provider=USGS3DHPProvider(RecordingClient())
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError,"fixed authoritative"):
                provider.execute(AcquisitionRequest(
                    "acq-bad","usgs-3dhp","query_geometry",{
                        "aoi_id":"aoi-test","dataset":"flowlines","layer_url":"https://example.com/0"
                    },Path(tmp),aoi=square_aoi(),
                ))

    def test_dry_run_does_not_query_service(self):
        client=RecordingClient()
        provider=USGS3DHPProvider(client)
        with tempfile.TemporaryDirectory() as tmp:
            result=provider.execute(AcquisitionRequest(
                "acq-dry","usgs-3dhp","query_geometry",{"aoi_id":"aoi-test","dataset":"flowlines"},Path(tmp),True,aoi=square_aoi(),
            ))
            self.assertEqual(result.status,"completed")
            self.assertEqual(client.calls,[])


if __name__ == "__main__": unittest.main()
