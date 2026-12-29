#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator


RECONCILIATION_GLOB = 'research/*/*-publication-source-reconciliation.yml'
SCHEMA_PATH = Path('shared/schemas/publication-source-reconciliation.schema.json')
SOURCE_DOCUMENT_ROOT = Path('catalogs/source-documents')


def load_yaml(path: Path) -> object:
    return yaml.safe_load(path.read_text(encoding='utf-8')) or {}


def validate_reconciliations(root: Path = Path('.')) -> list[str]:
    errors: list[str] = []
    schema_path = root / SCHEMA_PATH
    schema = json.loads(schema_path.read_text(encoding='utf-8'))
    validator = Draft202012Validator(schema)

    source_ids: set[str] = set()
    for path in sorted((root / SOURCE_DOCUMENT_ROOT).glob('*.yml')):
        record = load_yaml(path)
        if isinstance(record, dict) and record.get('id'):
            source_ids.add(str(record['id']))

    for path in sorted(root.glob(RECONCILIATION_GLOB)):
        record = load_yaml(path)
        for error in sorted(validator.iter_errors(record), key=lambda item: list(item.absolute_path)):
            location = '.'.join(str(part) for part in error.absolute_path) or '<record>'
            errors.append(f'{path}: schema {location}: {error.message}')
        if not isinstance(record, dict):
            continue

        canonical = record.get('canonical_sources') or []
        alternates = record.get('alternate_renditions') or []
        missing = record.get('known_missing') or []
        summary = record.get('summary') or {}

        expected_counts = {
            'canonical_source_count': len(canonical),
            'alternate_rendition_count': len(alternates),
            'known_missing_count': len(missing),
        }
        for field, actual in expected_counts.items():
            if summary.get(field) != actual:
                errors.append(f'{path}: summary.{field} must equal {actual}')

        seen: set[str] = set()
        for index, item in enumerate(canonical):
            if not isinstance(item, dict):
                continue
            source_id = str(item.get('source_document_id') or '')
            if source_id in seen:
                errors.append(f'{path}: duplicate canonical source {source_id!r}')
            seen.add(source_id)
            if source_id not in source_ids:
                errors.append(f'{path}: canonical source {source_id!r} does not resolve')

        for index, item in enumerate(alternates):
            if not isinstance(item, dict):
                continue
            source_id = str(item.get('source_document_id') or '')
            if source_id not in seen:
                errors.append(
                    f'{path}: alternate_renditions[{index}] references non-canonical source {source_id!r}'
                )

        scope = record.get('scope') or {}
        if scope.get('publication_source_reconciliation_complete') and missing:
            errors.append(
                f'{path}: reconciliation cannot be complete while known_missing contains entries'
            )

    return errors


def main() -> int:
    errors = validate_reconciliations()
    if errors:
        print('Publication-source reconciliation errors:', file=sys.stderr)
        print('\n'.join(f'  - {error}' for error in errors), file=sys.stderr)
        return 1
    count = len(list(Path('.').glob(RECONCILIATION_GLOB)))
    print(f'Validated {count} publication-source reconciliation record(s).')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
