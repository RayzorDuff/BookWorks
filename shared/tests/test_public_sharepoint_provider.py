from __future__ import annotations

from io import BytesIO
from pathlib import Path
from unittest.mock import patch
import tempfile
import unittest
import zipfile

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.public_sharepoint import PublicSharePointLibraryProvider


class _Headers(dict):
    def get(self, key, default=None):
        return super().get(key, default)


class _Response:
    def __init__(self, body: bytes, *, url: str, content_type: str = "application/zip"):
        self._body = body
        self._url = url
        self.status = 200
        self.headers = _Headers({"Content-Type": content_type})

    def read(self):
        return self._body

    def geturl(self):
        return self._url

    def close(self):
        pass


def _zip_bytes(entries):
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for path, body, date_time in entries:
            info = zipfile.ZipInfo(path, date_time=date_time)
            zf.writestr(info, body)
    return buffer.getvalue()


class PublicSharePointLibraryProviderTests(unittest.TestCase):
    share_url = "https://example.sharepoint.com/:f:/s/hoa/ExampleToken"

    def _request(self, root: Path, **parameters):
        defaults = {
            "share_url": self.share_url,
            "allowed_hosts": ["example.sharepoint.com"],
            "selection_rules": [
                {
                    "id": "filing-12",
                    "title": "Filing 12 Supplemental Declaration",
                    "include_regex": r"(?i)filing[ _-]*12.*supplement|supplement.*filing[ _-]*12",
                }
            ],
        }
        defaults.update(parameters)
        return AcquisitionRequest(
            job_id="acq-test-sharepoint",
            provider="public-sharepoint-library",
            operation="download_dataset",
            parameters=defaults,
            archive_root=root,
        )

    def test_archives_folder_and_selects_latest_matching_pdf(self):
        body = _zip_bytes(
            [
                ("Covenants/Filing 12 Supplemental 2019.pdf", b"old", (2019, 1, 2, 3, 4, 5)),
                ("Covenants/Filing 12 Supplemental 2026.pdf", b"new", (2026, 6, 7, 8, 9, 10)),
                ("Covenants/Master Declaration.pdf", b"master", (2020, 1, 1, 0, 0, 0)),
            ]
        )
        provider = PublicSharePointLibraryProvider(
            opener=lambda request, timeout=90: _Response(body, url=request.full_url)
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(self._request(Path(tmp)))
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.metadata["selected_count"], 1)
            selected = [p for p in result.artifacts if p.parent.name == "selected"]
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0].read_bytes(), b"new")
            self.assertTrue(any(p.suffix == ".zip" for p in result.artifacts))
            self.assertTrue(any(p.name.startswith("manifest-") for p in result.artifacts))

    def test_missing_required_rule_is_partial(self):
        body = _zip_bytes([("Other.pdf", b"x", (2026, 1, 1, 0, 0, 0))])
        provider = PublicSharePointLibraryProvider(
            opener=lambda request, timeout=90: _Response(body, url=request.full_url)
        )
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(self._request(Path(tmp)))
            self.assertEqual(result.status, "partial")
            self.assertEqual(result.metadata["missing_required_rule_ids"], ["filing-12"])

    def test_rejects_unsafe_zip_entry(self):
        body = _zip_bytes([("../escape.pdf", b"x", (2026, 1, 1, 0, 0, 0))])
        provider = PublicSharePointLibraryProvider(
            opener=lambda request, timeout=90: _Response(body, url=request.full_url)
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError, "Unsafe path"):
                provider.execute(self._request(Path(tmp)))

    def test_fails_closed_on_microsoft_login_redirect(self):
        provider = PublicSharePointLibraryProvider(
            opener=lambda request, timeout=90: _Response(
                b"<html>login</html>",
                url="https://login.microsoftonline.com/example",
                content_type="text/html",
            )
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError, "without authentication"):
                provider.execute(self._request(Path(tmp)))


    def test_browser_assisted_local_zip_bypasses_network_and_is_archived(self):
        body = _zip_bytes(
            [
                ("Covenants/Filing 12 Supplemental 2026.pdf", b"new", (2026, 6, 7, 8, 9, 10)),
                ("Covenants/Master Declaration.pdf", b"master", (2020, 1, 1, 0, 0, 0)),
            ]
        )
        def fail(*args, **kwargs):
            raise AssertionError("network should not be called when browser ZIP override is supplied")

        provider = PublicSharePointLibraryProvider(opener=fail)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_zip = root / "Foundational Documents.zip"
            source_zip.write_bytes(body)
            with patch.dict("os.environ", {"BOOKWORKS_SHAREPOINT_SOURCE_ZIP": str(source_zip)}):
                result = provider.execute(self._request(root / "archive"))
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.metadata["acquisition_mode"], "browser-assisted-local-zip")
            self.assertEqual(result.metadata["source_zip_filename"], source_zip.name)
            self.assertEqual(result.metadata["selected_count"], 1)
            archived_zips = [p for p in result.artifacts if p.suffix == ".zip"]
            self.assertEqual(len(archived_zips), 1)
            self.assertEqual(archived_zips[0].read_bytes(), body)

    def test_browser_assisted_local_zip_rejects_non_zip(self):
        provider = PublicSharePointLibraryProvider(opener=lambda *args, **kwargs: None)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "not-a-zip.bin"
            source.write_bytes(b"not zip")
            with patch.dict("os.environ", {"BOOKWORKS_SHAREPOINT_SOURCE_ZIP": str(source)}):
                with self.assertRaisesRegex(ProviderError, "not a readable ZIP"):
                    provider.execute(self._request(Path(tmp) / "archive"))

    def test_dry_run_is_network_free(self):
        def fail(*args, **kwargs):
            raise AssertionError("network should not be called")

        provider = PublicSharePointLibraryProvider(opener=fail)
        with tempfile.TemporaryDirectory() as tmp:
            request = self._request(Path(tmp))
            request = AcquisitionRequest(**{**request.__dict__, "dry_run": True})
            result = provider.execute(request)
            self.assertEqual(result.status, "completed")
            self.assertIn("Would download", result.message)
            self.assertGreaterEqual(len(result.metadata["planned_download_urls"]), 1)


if __name__ == "__main__":
    unittest.main()
