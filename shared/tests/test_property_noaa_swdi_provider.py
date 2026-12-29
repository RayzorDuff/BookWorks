from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from shared.providers.base import AcquisitionRequest
from shared.providers.noaa_swdi import NOAASWDIProvider
from shared.providers.registry import provider_registry


class _Response:
    status = 200
    def __init__(self, body: bytes): self._body = body
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return self._body


class NOAASWDIProviderTests(unittest.TestCase):
    def request(self, root: Path, **parameters):
        params = {
            "aoi_id": "aoi-test",
            "dataset": "nx3hail",
            "mode": "tile_summary",
            "start_date": "2024-01-01",
            "end_date": "2025-01-02",
        }
        params.update(parameters)
        return AcquisitionRequest(
            job_id="acq-test-swdi",
            provider="noaa-swdi",
            operation="download_dataset",
            parameters=params,
            archive_root=root,
            dry_run=False,
            aoi={"id": "aoi-test", "bounds": [-105.1, 40.1, -104.9, 40.3]},
        )

    def test_registry_includes_provider(self):
        self.assertIn("noaa-swdi", provider_registry())

    def test_chunks_are_at_most_one_year_and_cover_requested_period(self):
        chunks = NOAASWDIProvider._chunks(date(2024, 1, 1), date(2025, 1, 2))
        self.assertEqual(chunks[0], (date(2024, 1, 1), date(2025, 1, 1)))
        self.assertEqual(chunks[-1], (date(2025, 1, 1), date(2025, 1, 3)))

    def test_download_archives_consolidated_tile_summary(self):
        calls = []
        def opener(request, timeout=0):
            calls.append(request.full_url)
            return _Response(b"day,centerlat,centerlon,fcount\n20240101,40.2,-105.0,2\n")
        with TemporaryDirectory() as td:
            provider = NOAASWDIProvider(opener=opener)
            result = provider.download_dataset(self.request(Path(td)))
            self.assertEqual(result.status, "completed")
            self.assertEqual(len(calls), 2)
            self.assertTrue(all("nx3hail" in url and "tilesum%3A-105.000000%2C40.200000" in url for url in calls))
            payload = json.loads(result.artifacts[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["record_type"], "noaa_swdi_hail_tile_summary")
            self.assertEqual(len(payload["chunks"]), 2)
            self.assertEqual(payload["tile_resolution_degrees"], 0.1)
            self.assertIn("not parcel damage", " ".join(payload["limitations"]))


if __name__ == "__main__":
    unittest.main()
