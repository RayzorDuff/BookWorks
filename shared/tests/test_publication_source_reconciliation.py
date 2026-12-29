from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import yaml

from shared.scripts.validate_publication_source_reconciliation import validate_reconciliations


class PublicationSourceReconciliationTests(unittest.TestCase):
    def make_root(self, *, missing=None, complete=True, canonical_count=1) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / 'shared/schemas').mkdir(parents=True)
        (root / 'catalogs/source-documents').mkdir(parents=True)
        (root / 'research/example-records').mkdir(parents=True)
        schema = json.loads(Path('shared/schemas/publication-source-reconciliation.schema.json').read_text())
        (root / 'shared/schemas/publication-source-reconciliation.schema.json').write_text(json.dumps(schema))
        (root / 'catalogs/source-documents/source-one.yml').write_text('id: source-one\n')
        record = {
            'record_type': 'publication_source_reconciliation',
            'case_id': 'case-one',
            'publication_ids': ['publication-one'],
            'reconciliation_version': 1,
            'scope': {
                'source_classes': ['hearing_transcript'],
                'controlling_source_review_complete': True,
                'publication_source_reconciliation_complete': complete,
            },
            'summary': {
                'canonical_source_count': canonical_count,
                'alternate_rendition_count': 0,
                'known_missing_count': len(missing or []),
            },
            'canonical_sources': [
                {'source_document_id': 'source-one', 'source_class': 'hearing_transcript', 'event_date': '2024-01-01'}
            ],
            'alternate_renditions': [],
            'known_missing': missing or [],
        }
        path = root / 'research/example-records/case-one-publication-source-reconciliation.yml'
        path.write_text(yaml.safe_dump(record, sort_keys=False))
        return root

    def test_valid_reconciliation(self):
        self.assertEqual(validate_reconciliations(self.make_root()), [])

    def test_count_mismatch_is_rejected(self):
        errors = validate_reconciliations(self.make_root(canonical_count=2))
        self.assertTrue(any('canonical_source_count' in error for error in errors))

    def test_complete_with_missing_source_is_rejected(self):
        errors = validate_reconciliations(self.make_root(missing=[{'description': 'missing'}]))
        self.assertTrue(any('cannot be complete' in error for error in errors))


if __name__ == '__main__':
    unittest.main()
