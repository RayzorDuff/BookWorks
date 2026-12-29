from __future__ import annotations

from io import BytesIO
from pathlib import Path
import tempfile
import unittest

from shared.providers.base import AcquisitionRequest, ProviderError
from shared.providers.public_document import PublicDocumentProvider


class _Headers(dict):
    def get(self, key, default=None):
        return super().get(key, default)


class _Response:
    def __init__(self, body: bytes, *, url: str, content_type: str = "text/html; charset=utf-8"):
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


class PublicDocumentProviderTests(unittest.TestCase):
    def _request(self, root: Path, **parameters):
        return AcquisitionRequest(
            job_id="acq-test-public-document",
            provider="public-document",
            operation="download_document",
            parameters=parameters,
            archive_root=root,
        )

    def test_archives_content_addressed_html_and_checks_required_text(self):
        body = b"<html><body>Weld County A (Agricultural) Zone District</body></html>"
        url = "https://www.weld.gov/example"
        provider = PublicDocumentProvider(opener=lambda request, timeout=45: _Response(body, url=url))
        with tempfile.TemporaryDirectory() as tmp:
            result = provider.execute(
                self._request(
                    Path(tmp),
                    url=url,
                    allowed_hosts=["www.weld.gov"],
                    authority="Weld County",
                    title="Current Planning",
                    expected_content_types=["text/html"],
                    required_text=["A (Agricultural) Zone District"],
                )
            )
            self.assertEqual(result.status, "completed")
            self.assertEqual(len(result.artifacts), 1)
            self.assertTrue(result.artifacts[0].name.startswith("document-"))
            self.assertEqual(result.artifacts[0].suffix, ".html")
            self.assertEqual(result.artifacts[0].read_bytes(), body)

    def test_rejects_non_allowlisted_redirect(self):
        source = "https://www.weld.gov/example"
        final = "https://unexpected.example/document"
        provider = PublicDocumentProvider(
            opener=lambda request, timeout=45: _Response(b"ok", url=final, content_type="text/plain")
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError, "non-allowlisted host"):
                provider.execute(
                    self._request(
                        Path(tmp),
                        url=source,
                        allowed_hosts=["www.weld.gov"],
                    )
                )

    def test_rejects_missing_required_text(self):
        url = "https://www.weld.gov/example"
        provider = PublicDocumentProvider(
            opener=lambda request, timeout=45: _Response(b"<html>other content</html>", url=url)
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ProviderError, "required text"):
                provider.execute(
                    self._request(
                        Path(tmp),
                        url=url,
                        allowed_hosts=["www.weld.gov"],
                        required_text=["Solar Energy Facility"],
                    )
                )

    def test_rejects_private_or_non_https_targets(self):
        provider = PublicDocumentProvider(opener=lambda request, timeout=45: None)
        with tempfile.TemporaryDirectory() as tmp:
            for url, host in [
                ("http://www.weld.gov/example", "www.weld.gov"),
                ("https://127.0.0.1/example", "127.0.0.1"),
            ]:
                with self.subTest(url=url), self.assertRaises(ProviderError):
                    provider.execute(
                        self._request(Path(tmp), url=url, allowed_hosts=[host])
                    )

    def test_dry_run_does_not_call_network(self):
        def fail(*args, **kwargs):
            raise AssertionError("network should not be called")
        provider = PublicDocumentProvider(opener=fail)
        with tempfile.TemporaryDirectory() as tmp:
            request = self._request(
                Path(tmp),
                url="https://www.weld.gov/example",
                allowed_hosts=["www.weld.gov"],
                title="Example",
            )
            request = AcquisitionRequest(**{**request.__dict__, "dry_run": True})
            result = provider.execute(request)
            self.assertEqual(result.status, "completed")
            self.assertIn("Would download", result.message)


if __name__ == "__main__":
    unittest.main()
