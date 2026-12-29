#!/usr/bin/env python3
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any

import yaml


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open('r', encoding='utf-8') as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f'{path}: expected YAML mapping')
    return data


def write_yaml(path: Path, data: dict[str, Any], dry_run: bool = False) -> None:
    if dry_run:
        print(f'[dry-run] would write {path}')
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as f:
        f.write('---\n')
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True, width=1000)


def ensure_catalog_record(path: Path, fact: dict[str, Any], source_doc: str) -> dict[str, Any]:
    data = load_yaml(path)
    if data:
        return data
    record_type = path.parent.name.rstrip('s') or 'catalog_record'
    return {
        'id': path.stem.replace('_', '-'),
        'record_type': record_type,
        'title': path.stem.replace('_', ' ').replace('-', ' ').title(),
        'status': 'draft',
        'confidence': fact.get('confidence') or 'medium',
        'summary': f'Catalog record created from extracted fact {fact.get("id")}.',
        'sources': [{'path': source_doc, 'description': 'Source document referenced by extraction record.'}],
        'facts': {},
        'open_questions': [],
        'review_notes': ['Created by extraction promotion workflow; human review recommended.'],
    }


def list_contains_mapping(items: list[Any], key: str, value: Any) -> bool:
    for item in items:
        if isinstance(item, dict) and item.get(key) == value:
            return True
    return False


def append_unique_mapping(items: list[Any], item: dict[str, Any], unique_key: str) -> bool:
    value = item.get(unique_key)
    if value is not None and list_contains_mapping(items, unique_key, value):
        return False
    items.append(item)
    return True


def append_source(record: dict[str, Any], source_doc: str, source_type: str | None) -> bool:
    sources = record.setdefault('sources', [])
    if not isinstance(sources, list):
        sources = []
        record['sources'] = sources
    source_item = {
        'path': source_doc,
        'description': 'Source document referenced by extraction record.',
    }
    if source_type:
        source_item['source_type'] = source_type
    source_item['last_verified'] = str(date.today())
    return append_unique_mapping(sources, source_item, 'path')


def promote_fact_to_record(
    record: dict[str, Any],
    fact: dict[str, Any],
    extraction_id: str,
    source_doc: str,
    source_document_id: str | None,
    source_type: str | None,
) -> bool:
    changed = False
    changed = append_source(record, source_doc, source_type) or changed

    facts = record.setdefault('facts', {})
    if not isinstance(facts, dict):
        facts = {}
        record['facts'] = facts

    observations = facts.setdefault('extracted_observations', [])
    if not isinstance(observations, list):
        observations = []
        facts['extracted_observations'] = observations

    observation = {
        'id': fact.get('id'),
        'assertion_type': fact.get('assertion_type'),
        'category': fact.get('category'),
        'confidence': fact.get('confidence'),
        'date_observed': fact.get('date_observed'),
        'date_inferred': fact.get('date_inferred'),
        'effective_from': fact.get('effective_from'),
        'effective_to': fact.get('effective_to'),
        'statement': fact.get('statement'),
        'speaker_entity_id': fact.get('speaker_entity_id'),
        'issuing_entity_id': fact.get('issuing_entity_id'),
        'subject_ids': fact.get('subject_ids'),
        'affected_entity_ids': fact.get('affected_entity_ids'),
        'issue_ids': fact.get('issue_ids'),
        'dispute_status': fact.get('dispute_status'),
        'operative_status': fact.get('operative_status'),
        'source': source_doc,
        'source_document_id': fact.get('source_document_id') or source_document_id,
        'citations': fact.get('citations'),
        # Retained for records created before typed citations were introduced.
        'source_location': fact.get('source_location'),
        'supporting_excerpt': fact.get('supporting_excerpt'),
        'extraction_record': f'extraction/processed/{extraction_id}.yml',
    }
    observation = {k: v for k, v in observation.items() if v not in (None, '', [])}
    changed = append_unique_mapping(observations, observation, 'id') or changed

    provenance = record.setdefault('extraction', {})
    if not isinstance(provenance, dict):
        provenance = {}
        record['extraction'] = provenance
    promoted_from = provenance.setdefault('promoted_from', [])
    if not isinstance(promoted_from, list):
        promoted_from = []
        provenance['promoted_from'] = promoted_from
    changed = append_unique_mapping(
        promoted_from,
        {'extraction_record': f'extraction/processed/{extraction_id}.yml', 'fact_id': fact.get('id'), 'source': source_doc},
        'fact_id',
    ) or changed
    provenance.setdefault('status', 'partial')
    provenance['last_promoted'] = str(date.today())
    return changed


def set_fact_promoted(fact: dict[str, Any]) -> bool:
    changed = False
    if fact.get('promoted_to_catalog') is not True:
        fact['promoted_to_catalog'] = True
        changed = True
    return changed


def process_extraction(path: Path, repo_root: Path, dry_run: bool = False) -> tuple[int, int]:
    extraction = load_yaml(path)
    extraction_id = extraction.get('id') or path.stem
    source_doc = extraction.get('source_document') or ''
    source_type = extraction.get('source_type')
    source_document_id = extraction.get('source_document_id')
    facts = extraction.get('facts') or []
    if not isinstance(facts, list):
        raise ValueError(f'{path}: facts must be a list')

    promoted = 0
    records_changed = 0
    extraction_changed = False

    for fact in facts:
        if not isinstance(fact, dict):
            continue
        targets = fact.get('catalog_targets') or fact.get('applies_to') or []
        if not isinstance(targets, list):
            continue
        valid_targets = [t for t in targets if isinstance(t, str) and t.startswith('catalogs/') and t.endswith(('.yml', '.yaml'))]
        for target in valid_targets:
            target_path = repo_root / target
            record = ensure_catalog_record(target_path, fact, source_doc)
            record_before = deepcopy(record)
            promote_fact_to_record(
                record, fact, extraction_id, source_doc, source_document_id, source_type
            )
            if record != record_before:
                write_yaml(target_path, record, dry_run=dry_run)
                records_changed += 1
        if valid_targets:
            extraction_changed = set_fact_promoted(fact) or extraction_changed
            promoted += 1

    if promoted and extraction.get('review_status') != 'promoted':
        extraction['review_status'] = 'promoted'
        extraction_changed = True
    if extraction_changed:
        write_yaml(path, extraction, dry_run=dry_run)

    return promoted, records_changed


def main() -> int:
    parser = argparse.ArgumentParser(description='Promote processed extraction facts into canonical BookWorks catalogs.')
    parser.add_argument('--processed-dir', default='extraction/processed', help='Directory containing processed extraction YAML files')
    parser.add_argument('--dry-run', action='store_true', help='Report actions without writing files')
    args = parser.parse_args()

    repo_root = Path.cwd()
    processed_dir = repo_root / args.processed_dir
    if not processed_dir.exists():
        print(f'No processed extraction directory found: {processed_dir}')
        return 0

    total_facts = 0
    total_records = 0
    for path in sorted(processed_dir.rglob('*.yml')):
        if path.name == 'README.md':
            continue
        promoted, records_changed = process_extraction(path, repo_root, dry_run=args.dry_run)
        if promoted or records_changed:
            print(f'{path}: promoted {promoted} fact(s), updated {records_changed} catalog record(s)')
        total_facts += promoted
        total_records += records_changed

    print(f'Promotion complete: {total_facts} fact(s), {total_records} catalog update(s).')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
