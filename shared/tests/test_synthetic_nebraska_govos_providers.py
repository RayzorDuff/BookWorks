"""Offline tests for the stateful-form and browser-driven adapters. All data is invented."""
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs

from shared.providers.base import AcquisitionRequest, ProviderError, ProviderSchemaError
from shared.providers.govos_publicsearch import GovOSPublicSearchProvider
from shared.providers.nebraska_assessors_online import NebraskaAssessorsOnlineProvider


class FakeResponse:
    def __init__(self, url: str, body: str) -> None:
        self.url = url
        self.body = body.encode()
        self.status = 200
        self.headers = {"Content-Type": "text/html"}

    def read(self) -> bytes:
        return self.body

    def geturl(self) -> str:
        return self.url

    def close(self) -> None:
        pass


class FakeOpener:
    """Returns scripted pages in order and records each request."""

    def __init__(self, *pages) -> None:
        self.pages = list(pages)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        path, body = self.pages.pop(0)
        return FakeResponse(f"https://example.invalid/{path}", body)


FORM = """<html><body><h1>Property Search</h1><form action="results.aspx">
<input type="hidden" name="__VIEWSTATE" value="state-token">
<input type="text" name="txtName"><input type="text" name="txtParcel">
<input type="submit" name="btnSubmit1" value="Parcel"><input type="submit" name="btnSubmit3" value="Name">
</form></body></html>"""


def results(name_header: str = "Name") -> str:
    return f"""<html><body>Nebraska Assessors Online<table>
<tr><th>Parcel</th><th>Photo</th><th>{name_header}</th><th>Parcel Address</th><th>Legal</th></tr>
<tr><td><a href="propdetail.aspx?id=1">999900000001</a></td><td></td><td>Example, Avery</td>
<td>100 Example Road</td><td>LOT 1 SAMPLE</td></tr></table></body></html>"""


DETAIL = """<html><body>Parcel 999900000001<form action="propdetail.aspx?id=1">
<input type="hidden" name="__VIEWSTATE" value="detail-token">
<input type="image" name="assessorhead1$imgDataSheet"></form></body></html>"""
SHEET = "<html><body><table><tr><td>Total Acres</td><td>12.50</td></tr></table></body></html>"

OWNER_PARAMS = {
    "county": "Deuel", "owner_name": "Example", "owner_definition_id": "def-x",
    "owners": [{"owner_id": "owner-x", "canonical_name": "Avery Example",
                "search_variants": ["Example, Avery"]}],
}


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_provider(self, provider, operation, parameters):
        return provider.execute(AcquisitionRequest(
            "job-synthetic", provider.name, operation, parameters, self.root))


class NebraskaTests(_Base):
    def run_nebraska(self, operation, parameters, *pages):
        opener = FakeOpener(*pages)
        provider = NebraskaAssessorsOnlineProvider(opener_factory=lambda: opener)
        return self.run_provider(provider, operation, dict(parameters)), opener

    def test_owner_search(self):
        result, opener = self.run_nebraska(
            "search_property_owner", OWNER_PARAMS,
            ("search.aspx", FORM), ("results.aspx", results()), ("propdetail.aspx", DETAIL))
        self.assertEqual(result.status, "completed")
        [candidate] = result.property_candidates
        self.assertEqual(candidate["identifiers"]["parcel_number"], "999900000001")
        self.assertEqual(len(result.artifacts), 2)
        posted = parse_qs(opener.requests[1].data.decode())
        self.assertEqual((posted["txtName"], posted["__VIEWSTATE"]), (["Example"], ["state-token"]))

    def test_parcel_search_archives_datasheet(self):
        result, _ = self.run_nebraska(
            "search_parcel", {"county": "Deuel", "parcel_number": "999900000001"},
            ("search.aspx", FORM), ("results.aspx", results()), ("propdetail.aspx", DETAIL),
            ("datasheet.aspx", SHEET))
        self.assertEqual((result.status, len(result.artifacts)), ("completed", 3))
        self.assertIn(12.5, [row["acres"] for row in result.metadata["acreage_observations"]])

    def test_changed_form_or_results_fails_closed(self):
        with self.assertRaisesRegex(ProviderError, "search form no longer"):
            self.run_nebraska("search_property_owner", OWNER_PARAMS,
                              ("search.aspx", "<html>Property Search (redesigned)</html>"))
        with self.assertRaisesRegex(ProviderError, "results page"):
            self.run_nebraska("search_property_owner", OWNER_PARAMS,
                              ("search.aspx", FORM), ("error.aspx", "<html>Unexpected</html>"))

    def test_parcel_search_renamed_column_fails_closed(self):
        with self.assertRaisesRegex(ProviderSchemaError, "layout/schema changed"):
            self.run_nebraska("search_parcel", {"county": "Deuel", "parcel_number": "999900000001"},
                              ("search.aspx", FORM), ("results.aspx", results("Holder")))

    def owner_search(self, body: str):
        result, _ = self.run_nebraska("search_property_owner", OWNER_PARAMS,
                                      ("search.aspx", FORM), ("results.aspx", body))
        return result

    def test_owner_search_renamed_column_fails_closed(self):
        with self.assertRaisesRegex(ProviderSchemaError, "layout/schema changed"):
            self.owner_search(results("Holder"))

    def test_owner_search_unreadable_pages_fail_closed(self):
        site = "<html><body>Nebraska Assessors Online"
        header = "<table><tr><th>Parcel</th><th>Photo</th><th>Name</th></tr>"
        cases = {
            "redesigned": f"{site}<div>cards</div></body></html>",
            "count without rows": f"{site}{header}</table>3 Records Found</body></html>",
            "unreadable rows": f"{site}{header}<tr><td></td><td></td><td>x</td></tr></table></body></html>",
            "chrome with detail link": f'{site}<a href="propdetail.aspx?id=1">x</a> MIPS Inc.</body></html>',
        }
        for label, body in cases.items():
            with self.subTest(label):
                with self.assertRaises(ProviderSchemaError):
                    self.owner_search(body)

    def test_owner_search_genuine_zero(self):
        site = "<html><body>Nebraska Assessors Online"
        for tail in ("<p>0 Records Found in 0.1 Seconds</p>", "<p>No records found</p>",
                     "<table><tr><th>Parcel</th><th>Photo</th><th>Name</th></tr></table>",
                     "<footer>Copyright 2000 MIPS Inc.</footer>"):
            with self.subTest(tail):
                result = self.owner_search(f"{site}{tail}</body></html>")
                self.assertEqual((result.status, result.metadata["search_result_classification"]),
                                 ("completed", "zero_result"))


class GovOSTests(_Base):
    PARAMS = {"base_url": "https://sample.co.publicsearch.us",
              "owners": [{"canonical_name": "Avery Example"}]}

    def run_govos(self, html):
        provider = GovOSPublicSearchProvider(search_runner=lambda *args: html)
        return self.run_provider(provider, "search_property_owner_history", dict(self.PARAMS))

    def test_parses_document_links(self):
        result = self.run_govos('<html><a href="/doc/999999999">SAMPLE  DEED</a></html>')
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.metadata["search_count"], 2)
        self.assertEqual(result.metadata["unique_document_count"], 1)
        summary = json.loads(result.artifacts[-1].read_text())
        self.assertEqual(summary["documents"][0]["text"], "SAMPLE DEED")

    def test_explicit_zero_is_classified(self):
        result = self.run_govos("<html>No results found</html>")
        self.assertEqual(result.metadata["capture_states"], ["explicit-zero"] * 2)

    def test_unrecognized_capture_fails_closed(self):
        for html in ("<html>new layout</html>", '<html>No results found "isLoading":true</html>',
                     "chrome-error://chromewebdata"):
            with self.subTest(html=html):
                with self.assertRaisesRegex(ProviderError, "not reviewable"):
                    self.run_govos(html)

    def test_marker_outside_visible_text_is_not_a_zero(self):
        for html in ('<html><script>var t = "No results found";</script><div>new layout</div></html>',
                     '<html><div style="display: none">No results found</div></html>',
                     '<html>10 results <p>No results found</p></html>'):
            with self.subTest(html=html):
                with self.assertRaisesRegex(ProviderError, "not reviewable"):
                    self.run_govos(html)

    def test_nonzero_count_without_links_fails_closed(self):
        with self.assertRaises(ProviderError):
            self.run_govos('<html>10 results <a href="/record/999999999">SAMPLE DEED</a></html>')


if __name__ == "__main__":
    unittest.main()
