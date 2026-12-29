from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shared.scripts import acquisition_queue


class AOIQueueTests(unittest.TestCase):
    def test_create_and_load_aoi_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(acquisition_queue, "AOI_ROOT", root):
                job = {
                    "id": "acq-test-aoi", "provider": "arcgis-rest", "provider_version": "1",
                    "publication_ids": ["example-publication"],
                }
                aoi_id = acquisition_queue.create_or_update_aoi_record(job, {
                    "id": "aoi-example", "title": "Example AOI",
                    "geometry": {"type": "Polygon", "coordinates": [[[0,0],[1,0],[1,1],[0,1],[0,0]]]},
                    "crs": {"wkid": 4326, "name": "WGS 84"},
                    "source_layer": "https://example.test/FeatureServer/0",
                    "source_feature_id": "7",
                })
                self.assertEqual(aoi_id, "aoi-example")
                loaded = acquisition_queue.load_aoi(aoi_id)
                self.assertEqual(loaded["provenance"]["provider"], "arcgis-rest")
                self.assertEqual(loaded["bounds"], [0.0, 0.0, 1.0, 1.0])
                self.assertEqual(
                    acquisition_queue.create_or_update_aoi_record(job, {
                        "id": "aoi-example", "title": "Example AOI",
                        "geometry": loaded["geometry"],
                    }),
                    "aoi-example",
                )

    def test_changed_geometry_requires_new_aoi_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(acquisition_queue, "AOI_ROOT", Path(tmp)):
                job = {"id": "acq-test-aoi", "provider": "arcgis-rest", "provider_version": "1", "publication_ids": []}
                acquisition_queue.create_or_update_aoi_record(job, {
                    "id": "aoi-example", "geometry": {"type":"Point","coordinates":[-104.7,40.3]}
                })
                with self.assertRaisesRegex(ValueError, "different geometry"):
                    acquisition_queue.create_or_update_aoi_record(job, {
                        "id": "aoi-example", "geometry": {"type":"Point","coordinates":[-104.6,40.3]}
                    })


if __name__ == "__main__":
    unittest.main()
