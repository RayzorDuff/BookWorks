from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from publication_profiles import profile_names, resolve_profile  # noqa: E402


class PublicationProfileTests(unittest.TestCase):
    def book(self):
        return {
            "title": "Example",
            "slug": "example",
            "privacy": "restricted",
            "outputs": {"docx": True},
            "chapters": ["chapters/canonical.md"],
            "appendices": [],
            "profiles": {
                "clean": {
                    "output_basename": "example-clean",
                    "audience": "court",
                    "flags": {"include_authority_appendix": True},
                    "version": "1.0.0",
                    "generated_content": {"parcels": {"catalog": "parcels"}},
                },
                "annotated": {
                    "output_basename": "example-annotated",
                    "audience": "attorney",
                    "appendices": ["appendices/authority.md"],
                    "flags": {"include_authority_notes": True},
                },
            },
        }

    def test_profiles_preserve_shared_canonical_chapters(self):
        book = self.book()
        clean = resolve_profile(book, "clean")
        annotated = resolve_profile(book, "annotated")
        self.assertEqual(clean["chapters"], ["chapters/canonical.md"])
        self.assertEqual(clean["version"], "1.0.0")
        self.assertEqual(clean["generated_content"], {"parcels": {"catalog": "parcels"}})
        self.assertEqual(annotated["chapters"], ["chapters/canonical.md"])
        self.assertIsNot(clean["chapters"], book["chapters"])

    def test_profile_can_add_overlay_appendix_without_text_fork(self):
        annotated = resolve_profile(self.book(), "annotated")
        self.assertEqual(annotated["appendices"], ["appendices/authority.md"])
        self.assertTrue(annotated["profile_flags"]["include_authority_notes"])
        self.assertFalse(annotated["profile_flags"]["include_mediation_only"])

    def test_default_publication_behavior_is_preserved(self):
        book = self.book()
        book.pop("profiles")
        self.assertEqual(profile_names(book), [])
        effective = resolve_profile(book, None)
        self.assertEqual(effective["output_basename"], "example")

    def test_unknown_profile_fails(self):
        with self.assertRaisesRegex(KeyError, "unknown publication profile"):
            resolve_profile(self.book(), "missing")


if __name__ == "__main__":
    unittest.main()
