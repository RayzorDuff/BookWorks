from pathlib import Path
import tempfile
import unittest

from shared.scripts.check_source_assets import find_violations


class CheckSourceAssetsTests(unittest.TestCase):
    def test_private_pdf_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "archive/legal/order.pdf"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"fixture")
            allowlist = root / "shared/config/source-assets-allowlist.txt"
            self.assertEqual(find_violations(root, allowlist), ["archive/legal/order.pdf"])

    def test_exact_allowlist_entry_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "archive/correspondence/example.eml"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"fixture")
            allowlist = root / "shared/config/source-assets-allowlist.txt"
            allowlist.parent.mkdir(parents=True)
            allowlist.write_text("archive/correspondence/example.eml\n", encoding="utf-8")
            self.assertEqual(find_violations(root, allowlist), [])


    def test_large_bulk_acquisition_dataset_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dataset = root / "archive/acquisitions/boulder-county/datasets/2026-08-24/owner-address.csv"
            dataset.parent.mkdir(parents=True)
            with dataset.open("wb") as fh:
                fh.truncate(26 * 1024 * 1024)
            allowlist = root / "shared/config/source-assets-allowlist.txt"
            self.assertEqual(
                find_violations(root, allowlist),
                ["archive/acquisitions/boulder-county/datasets/2026-08-24/owner-address.csv"],
            )

    def test_fixture_directory_is_not_protected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = root / "archive/fixtures/sample.pdf"
            fixture.parent.mkdir(parents=True)
            fixture.write_bytes(b"fixture")
            allowlist = root / "shared/config/source-assets-allowlist.txt"
            self.assertEqual(find_violations(root, allowlist), [])


if __name__ == "__main__":
    unittest.main()
