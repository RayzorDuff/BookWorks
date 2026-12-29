"""Changed-schema versus genuine-zero behaviour for the remaining adapters. All data is invented."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import yaml

from shared.providers.base import AcquisitionRequest, ProviderSchemaError
from shared.providers.gmail_api import GmailApiClient
from shared.providers.noaa_swdi import NOAASWDIProvider
from shared.providers.public_frontsteps import PublicFrontStepsLibraryProvider
from shared.providers.usda_cdl import CroplandCROSImageClient, CropScapeClient
from shared.providers.usda_naip import USDANAIPProvider
from shared.providers.valhalla import ValhallaClient
from shared.scripts.generate_property_parcel_context_maps import parse_road_features


class Response:
    def __init__(self, body, url="https://example.invalid/folder") -> None:
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.url = url
        self.status = self.status_code = 200
        self.headers = {"Content-Type": "text/html"}
        self.text = ""

    def read(self):
        return self.body

    def geturl(self):
        return self.url

    def json(self):
        return json.loads(self.body)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def gmail(payload):
    class Session:
        def get(self, url, params, timeout):
            return Response(payload)
    return GmailApiClient(Session())


class GmailTests(unittest.TestCase):
    def test_changed_list_responses_fail_closed(self):
        for payload in ({}, {"resultSizeEstimate": 3}, {"items": [], "resultSizeEstimate": 0},
                        {"messages": [{"messageId": "m1"}]}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderSchemaError):
                    gmail(payload).list_messages(query="subject:invented")
        for payload in ({}, {"historyId": "2", "changes": []}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderSchemaError):
                    gmail(payload).list_history("1")
        with self.assertRaises(ProviderSchemaError):
            gmail({"id": "t1"}).get_thread_message_identities("t1")

    def test_genuine_empty_responses(self):
        self.assertEqual(gmail({"resultSizeEstimate": 0}).list_messages(query="x"), ([], 1))
        self.assertFalse(gmail({"historyId": "2"}).list_history("1").has_changes)


class CropDataTests(unittest.TestCase):
    def test_unreadable_statistics_rows_fail_closed(self):
        for payload in ({"rows": ["renamed"]}, {"rows": [{"klass": 1}]}):
            with self.subTest(payload=payload):
                with self.assertRaises(ProviderSchemaError):
                    CropScapeClient._rows(payload)
        self.assertEqual(CropScapeClient._rows({"rows": []}), [])

    def test_changed_class_table_fails_closed(self):
        for payload in ({"rows": []}, {"features": [{"attributes": {"Code": 1}}]}):
            client = CroplandCROSImageClient(opener=lambda req, timeout: Response(payload))
            with self.assertRaises(ProviderSchemaError):
                client._class_lookup()


class ImageryAndRoutingTests(unittest.TestCase):
    def test_naip_changed_identify_response(self):
        for identification in ({}, {"catalogItems": {"features": [{"attributes": {"Kind": 1}}]}}):
            with self.assertRaises(ProviderSchemaError):
                USDANAIPProvider._raster_items([identification], [[-104.0, 40.0]])
        self.assertEqual(USDANAIPProvider._raster_items([{"catalogItems": {"features": []}}], [[0, 0]]), [])

    def test_valhalla_without_contours(self):
        client = ValhallaClient(opener=lambda req, timeout: Response({"type": "FeatureCollection", "features": []}))
        with self.assertRaises(ProviderSchemaError):
            client.isochrone("https://example.invalid/isochrone", {})


class HailAndLibraryTests(unittest.TestCase):
    def test_noaa_non_csv_response_fails_closed(self):
        for body in (b"<html>maintenance</html>", b"", b"Service moved"):
            provider = NOAASWDIProvider(opener=lambda req, timeout: Response(body))
            with self.assertRaises(ProviderSchemaError):
                provider._get("https://example.invalid/swdi")
        body = b"day,centerlat,centerlon,fcount\n"
        self.assertEqual(NOAASWDIProvider(opener=lambda req, timeout: Response(body))._get(
            "https://example.invalid/swdi"), body)

    def search_folder(self, html):
        provider = PublicFrontStepsLibraryProvider(opener=lambda req, timeout: Response(html))
        parameters = {"folder_url": "https://example.invalid/folder", "allowed_hosts": ["example.invalid"],
                      "selection_rules": [{"id": "rules", "include_regex": "Rules", "required": False}]}
        with tempfile.TemporaryDirectory() as tmp:
            return provider.execute(AcquisitionRequest(
                "job-synthetic", provider.name, "download_dataset", parameters, Path(tmp)))

    def test_frontsteps_folder_without_links(self):
        with self.assertRaises(ProviderSchemaError):
            self.search_folder(b"<html><div>cards</div></html>")
        self.assertEqual(self.search_folder(b"<html>No documents</html>").metadata["selected_count"], 0)


class RoadFeatureTests(unittest.TestCase):
    def test_changed_road_response_fails_closed(self):
        for data in ({}, {"features": [{"attributes": {"ROAD": "A"}}]}):
            with self.assertRaisesRegex(RuntimeError, "layout/schema changed"):
                parse_road_features(data)
        self.assertEqual(parse_road_features({"features": []}), [])


class QueueRunnerTests(unittest.TestCase):
    def test_schema_error_is_recorded_as_failed(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        import acquisition_queue as queue

        class Changed:
            version = "1"

            def execute(self, request):
                # The runner imports providers as a top-level package.
                raise queue.ProviderError("layout/schema changed: invented", retryable=False)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.yml"
            path.write_text(yaml.safe_dump({
                "id": "job-synthetic", "provider": "sample", "operation": "search_parcel",
                "status": "queued", "parameters": {}, "dry_run": True}))
            with mock.patch.object(queue, "get_provider", return_value=Changed()):
                self.assertEqual(queue.run_job(path), 1)
            job = yaml.safe_load(path.read_text())
        self.assertEqual(job["status"], "failed")
        self.assertIn("layout/schema changed", job["last_error"])


if __name__ == "__main__":
    unittest.main()
