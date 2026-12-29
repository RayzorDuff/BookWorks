"""Offline tests for the HTML-scraping county adapters. All data is invented."""
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError, URLError

from shared.providers.base import AcquisitionRequest, ProviderError, ProviderSchemaError
from shared.providers.logan_county import LoganCountyProvider
from shared.providers.pueblo_county import PuebloCountyProvider
from shared.providers.weld_county import WeldCountyProvider


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self.body = body
        self.status = status
        self.headers = {"Content-Type": "text/html"}

    def read(self) -> bytes:
        return self.body

    def geturl(self) -> str:
        return "https://example.invalid/results"

    def close(self) -> None:
        pass


def opener_for(body: bytes, status: int = 200):
    return lambda req, timeout: FakeResponse(body, status)


def raising(exc):
    def opener(req, timeout):
        raise exc
    return opener


def page(title: str, rows_html: str) -> bytes:
    return f"<!doctype html><html><body><h1>{title}</h1>{rows_html}</body></html>".encode()


WELD_TABLE = """<table>
<tr><th>Account</th><th>Parcel</th><th>Owner</th><th>Location</th><th>Subdivision</th></tr>
<tr><td>X0000001</td><td>999900000001</td><td>Example, Avery</td><td>100 Example Road</td><td>SAMPLE SUB</td></tr>
<tr><td>X0000002</td><td>999900000002</td><td>Placeholder, Jordan</td><td>Weld County</td><td></td></tr>
</table>"""


def gsa_table(owner_header: str = "Owner Name") -> str:
    return f"""<table>
<tr><th>Parcel ID</th><th>{owner_header}</th><th>Site Address</th><th>Net Assessed Value</th></tr>
<tr><td>999900000001</td><td>Example, Avery</td><td>100  Example Road</td><td>$12,345</td></tr>
<tr><td>999900000002</td><td>Placeholder, Jordan</td><td>200 Example Road</td><td>$1</td></tr>
</table>"""


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def request(self, provider: str, operation: str, parameters: dict):
        return AcquisitionRequest("job-synthetic", provider, operation, parameters, self.root)


class WeldCountyTests(_Base):
    PARAMS = {"owner_name": "Example, Avery", "owner_id": "owner-x", "owner_definition_id": "def-x"}

    def run_search(self, opener):
        return WeldCountyProvider(opener=opener).execute(
            self.request("weld-county", "search_property_owner", dict(self.PARAMS)))

    def test_parses_owner_table(self):
        body = page("Weld County Property Portal", WELD_TABLE)
        result = self.run_search(opener_for(body))
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.artifacts[0].read_bytes(), body)
        first, second = result.property_candidates
        self.assertEqual(first["identifiers"]["parcel_number"], "999900000001")
        self.assertEqual(first["identifiers"]["account_number"], "X0000001")
        self.assertEqual(first["ownership"]["matches"][0]["match_basis"], "exact_variant")
        self.assertEqual(first["property"]["property_address"], "100 Example Road")
        self.assertEqual(second["ownership"]["matches"][0]["match_basis"], "manual_review")
        self.assertIsNone(second["property"]["property_address"])

    def test_unrecognized_page_fails_closed(self):
        with self.assertRaisesRegex(ProviderError, "did not match"):
            self.run_search(opener_for(page("Sign in to continue", "")))
        self.assertEqual(list(self.root.rglob("*.html")), [])

    def test_network_failure_is_retryable(self):
        with self.assertRaises(ProviderError) as ctx:
            self.run_search(raising(URLError("offline")))
        self.assertTrue(ctx.exception.retryable)


class WeldColumnDriftTests(_Base):
    def search(self, rows_html: str):
        provider = WeldCountyProvider(opener=opener_for(page("Weld County Property Portal", rows_html)))
        return provider.execute(
            self.request("weld-county", "search_property_owner", {"owner_name": "Example, Avery"}))

    def test_renamed_result_column_fails_closed(self):
        with self.assertRaisesRegex(ProviderSchemaError, "layout/schema changed"):
            self.search(WELD_TABLE.replace("<th>Owner</th>", "<th>Holder</th>"))

    def test_unreadable_or_missing_results_fail_closed(self):
        header = WELD_TABLE.split("</tr>")[0] + "</tr></table>"
        cases = {
            "blank page": "<div>Redesigned</div>",
            "hidden marker": "<script>var m = 'No results found';</script><div hidden>No results found</div>",
            "marker beside renamed table": WELD_TABLE.replace("<th>Owner</th>", "<th>Holder</th>") + "No results found",
            "rows unreadable": header.replace("</table>", "<tr><td>only</td><td>two</td></tr></table>"),
            "count without rows": header + "<p>12 results found</p>",
        }
        for label, rows_html in cases.items():
            with self.subTest(label):
                with self.assertRaises(ProviderSchemaError):
                    self.search(rows_html)

    def test_genuine_zero_result(self):
        header = WELD_TABLE.split("</tr>")[0] + "</tr></table>"
        cases = (header, "<p>No records found.</p>",
                 header.replace("</table>", "<tr><td colspan=5>No results found</td></tr></table>"))
        for rows_html in cases:
            with self.subTest(rows_html):
                result = self.search(rows_html)
                self.assertEqual((result.status, result.property_candidates), ("completed", []))


class GsaOwnerSearchTests(_Base):
    CASES = (
        (PuebloCountyProvider, "pueblo-county", "Pueblo County Assessor"),
        (LoganCountyProvider, "logan-county", "Logan County Assessor"),
    )

    def run_search(self, cls, name, opener):
        return cls(opener=opener).execute(
            self.request(name, "search_property_owner", {"owner_name": "Example, Avery"}))

    def test_parses_only_matching_owner(self):
        for cls, name, title in self.CASES:
            with self.subTest(name):
                result = self.run_search(cls, name, opener_for(page(f"{title} Parcel Search Results", gsa_table())))
                self.assertEqual(result.status, "completed")
                [candidate] = result.property_candidates
                self.assertEqual(candidate["identifiers"]["parcel_number"], "999900000001")
                self.assertEqual(candidate["property"]["property_address"], "100 Example Road")
                self.assertEqual(candidate["property"]["assessor_value"], 12345.0)

    def test_unrecognized_page_and_http_error_fail_closed(self):
        for cls, name, _ in self.CASES:
            with self.subTest(name):
                with self.assertRaisesRegex(ProviderError, "did not match"):
                    self.run_search(cls, name, opener_for(page("Access check", "")))
                error = HTTPError("https://example.invalid", 503, "down", {}, None)
                with self.assertRaises(ProviderError) as ctx:
                    self.run_search(cls, name, raising(error))
                self.assertTrue(ctx.exception.retryable)

    def test_renamed_result_column_fails_closed(self):
        for cls, name, title in self.CASES:
            body = page(f"{title} Parcel Search Results", gsa_table("Owner Of Record"))
            with self.assertRaisesRegex(ProviderSchemaError, "layout/schema changed"):
                self.run_search(cls, name, opener_for(body))

    def test_results_heading_without_table_or_marker_fails_closed(self):
        for cls, name, title in self.CASES:
            with self.subTest(name):
                with self.assertRaises(ProviderSchemaError):
                    self.run_search(cls, name, opener_for(page(f"{title} Parcel Search Results", "<div>cards</div>")))

    def test_genuine_zero_result(self):
        header = gsa_table().split("</tr>")[0] + "</tr></table>"
        for cls, name, title in self.CASES:
            for rows_html in (header, "<div>No matches found.</div>"):
                with self.subTest(name, rows=rows_html):
                    result = self.run_search(cls, name, opener_for(page(f"{title} Parcel Search Results", rows_html)))
                    self.assertEqual((result.status, result.property_candidates), ("completed", []))


class LoganParcelDetailTests(_Base):
    BODY = page("Logan County Assessor", """<h2>Parcel 999900000001</h2><h3>Parcel Summary</h3>
<p>Owner</p><p>Example, Avery</p><p>Location</p><p>100 Example Road</p><p>Use Code</p><p>0000</p>
<p>Neighborhood</p><p>SAMPLE AREA</p><p>Legal Description</p><p>LOT 1 SAMPLE SUB</p>
<p>Click map to navigate</p><p>Acreage</p><p>1,234.50</p><p>Section</p><p>DRYFARM LAND</p>""")

    def run_parcel(self, observed: str, body: bytes = None):
        parameters = {
            "parcel_number": "999900000001",
            "owner_matches": [{"observed_name": observed, "owner_definition_id": "def-x",
                               "owner_id": "owner-x", "canonical_name": "Avery Example"}],
        }
        return LoganCountyProvider(opener=opener_for(body or self.BODY)).execute(
            self.request("logan-county", "search_parcel", parameters))

    def test_parses_parcel_detail(self):
        [candidate] = self.run_parcel("Example, Avery").property_candidates
        self.assertEqual(candidate["property"]["acreage"], 1234.5)
        self.assertEqual(candidate["property"]["property_address"], "100 Example Road")
        self.assertEqual(candidate["property"]["legal_description"], "LOT 1 SAMPLE SUB")
        self.assertEqual(candidate["classification"]["dryland_farm_status"], "dryland")

    def test_changed_owner_or_page_fails_closed(self):
        with self.assertRaisesRegex(ProviderError, "no longer shows expected owner"):
            self.run_parcel("Placeholder, Jordan")
        with self.assertRaisesRegex(ProviderError, "did not match"):
            self.run_parcel("Example, Avery", page("Logan County Assessor", "<p>Redesigned</p>"))


if __name__ == "__main__":
    unittest.main()
