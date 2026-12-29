from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from render_generated_content import (  # noqa: E402
    operative_provision_visible,
    render_operative_provisions,
)


def provision(classification: str, profiles: list[str], limitation=None):
    return {
        "id": f"test-{classification}",
        "title": "Test provision",
        "facts": {
            "operative_language": "The parties shall follow the stated procedure.",
            "authority": {
                "classification": classification,
                "rationale": "Source-grounded rationale.",
                "limitation": limitation,
                "citations": [{"source_document_id": "source-order", "paragraph": "62"}],
            },
            "visibility": {"profiles": profiles},
        },
    }


class LegalAnnotationRenderingTests(unittest.TestCase):
    def test_hyphenated_profile_maps_to_catalog_visibility_key(self):
        record = provision("existing_express", ["master_clean"])
        self.assertTrue(operative_provision_visible(record, "master-clean"))
        self.assertFalse(operative_provision_visible(record, "mediation"))

    def test_clean_profile_excludes_annotated_only_record(self):
        records = [
            provision("existing_express", ["master_clean", "master_annotated"]),
            provision("interpretation", ["master_annotated"]),
        ]
        rendered = render_operative_provisions(records, "master-clean")
        self.assertIn("Existing express authority", rendered)
        self.assertNotIn("Interpretation — counsel review", rendered)

    def test_annotation_uses_text_label_and_css_class(self):
        rendered = render_operative_provisions(
            [provision("existing_contextual", ["master_annotated"], "Not repeated verbatim.")],
            "master-annotated",
        )
        self.assertIn("Authority status: Existing contextual authority", rendered)
        self.assertIn(".legal-existing-contextual", rendered)
        self.assertIn("**Limitation:** Not repeated verbatim.", rendered)

    def test_no_visible_records_has_explicit_message(self):
        rendered = render_operative_provisions(
            [provision("mediation_only", ["mediation"])], "master-clean"
        )
        self.assertEqual(rendered, "No operative provisions are visible in this publication profile.")


if __name__ == "__main__":
    unittest.main()
