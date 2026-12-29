from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from shared.scripts.validate_reader_facing_content import validate


class ReaderFacingContentValidationTests(unittest.TestCase):
    def _atlas(self, chapter_text: str) -> Path:
        root = Path(tempfile.mkdtemp())
        atlas = root / "publications" / "example-atlas"
        (atlas / "chapters").mkdir(parents=True)
        (atlas / "book.yml").write_text(
            "title: Example\nslug: example-atlas\ntype: land-stewardship-atlas\nchapters:\n  - chapters/01.md\n",
            encoding="utf-8",
        )
        (atlas / "chapters" / "01.md").write_text(chapter_text, encoding="utf-8")
        return root

    def test_rejects_issue_reference(self):
        root = self._atlas("# Status\nComplete for Issue #0.\n")
        errors = validate(root)
        self.assertTrue(any("GitHub issue reference" in error for error in errors))

    def test_rejects_internal_acquisition_jargon(self):
        root = self._atlas("# Status\nThe public-data acquisition phase used an AOI.\n")
        errors = validate(root)
        self.assertTrue(any("acquisition-method terminology" in error for error in errors))
        self.assertTrue(any("internal AOI terminology" in error for error in errors))

    def test_ignores_generated_marker_comment(self):
        root = self._atlas("# Parcels\n<!-- BOOKWORKS_GENERATED: parcels -->\nReader-facing text.\n")
        self.assertEqual([], validate(root))

    def test_non_land_atlas_is_not_policed_by_this_rule(self):
        root = Path(tempfile.mkdtemp())
        pub = root / "publications" / "case"
        (pub / "chapters").mkdir(parents=True)
        (pub / "book.yml").write_text(
            "title: Case\nslug: case\ntype: legal\nchapters:\n  - chapters/01.md\n",
            encoding="utf-8",
        )
        (pub / "chapters" / "01.md").write_text("Issue #0 may be relevant.\n", encoding="utf-8")
        self.assertEqual([], validate(root))


if __name__ == "__main__":
    unittest.main()
