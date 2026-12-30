#!/usr/bin/env python3
from __future__ import annotations
from pathlib import Path, PurePosixPath
from datetime import date, datetime
import hashlib
import json
import sys
from typing import Any
import yaml
from jsonschema import Draft202012Validator

from asset_workspaces import (
    AssetResolutionError,
    AssetURIError,
    WorkspaceConfigError,
    load_asset_roots,
    resolve_verified_asset,
)
try:
    import collection_extensions
    from engine_context import ENGINE_ROOT, engine_path, enter_collection
except ModuleNotFoundError:
    from shared.scripts import collection_extensions
    from shared.scripts.engine_context import ENGINE_ROOT, engine_path, enter_collection

CATALOG_ROOT = Path('catalogs')
REQUIRED_TOP_LEVEL = {'id', 'title', 'status', 'confidence'}

VALID_ENTITY_TYPES = {
    'person', 'family', 'business', 'government_agency', 'contractor', 'organization',
}

SOURCE_DOCUMENT_SCHEMA = engine_path('shared/schemas/source-document.schema.json')
OPERATIVE_PROVISION_SCHEMA = engine_path('shared/schemas/operative-provision.schema.json')
RELATIONSHIP_SCHEMA = engine_path('shared/schemas/relationship.schema.json')
RELATIONSHIP_FIXTURES = engine_path('shared/fixtures/relationships')
EXTRACTED_FACTS_SCHEMA = engine_path('shared/schemas/extracted-facts.schema.json')
AREA_OF_INTEREST_SCHEMA = engine_path('shared/schemas/area-of-interest.schema.json')
EMAIL_SOURCE_SCHEMA = engine_path('shared/schemas/email-source.schema.json')
SOURCE_CORPUS_SCHEMA = engine_path('shared/schemas/source-corpus.schema.json')
PROCESSED_EXTRACTIONS = Path('extraction/processed')
EXTRACTION_FIXTURES = engine_path('shared/fixtures/extractions')

VALID_EXTRACTION_STATUSES = {
    'not_started',
    'source_collected',
    'partial',
    'extracted',
    'complete',
    'verified',
    'promoted',
    'needs_review',
}


def load_yaml(path: Path) -> Any:
    with path.open('r', encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_local_source(source_path: str) -> Path:
    path = Path(source_path).expanduser()
    return path if path.is_absolute() else Path.cwd() / path


def normalize_for_schema(value: Any) -> Any:
    """Convert YAML-native dates to their ISO representation for JSON Schema."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: normalize_for_schema(item) for key, item in value.items()}
    if isinstance(value, list):
        return [normalize_for_schema(item) for item in value]
    return value


def main() -> int:
    collection, _ = enter_collection()
    EXTENSION_VALIDATORS = collection_extensions.load(collection)[1]
    # Engine fixtures cite this repository's catalogs, not another collection's.
    engine_fixtures = collection == ENGINE_ROOT
    errors: list[str] = []
    warnings: list[str] = []

    try:
        asset_roots = load_asset_roots()
    except WorkspaceConfigError as exc:
        errors.append(str(exc))
        asset_roots = {}

    entity_ids: set[str] = set()
    property_ids: set[str] = set()
    source_document_ids: set[str] = set()
    relationship_ids: set[str] = set()
    aoi_ids: set[str] = set()
    publication_ids: set[str] = set()
    record_ids_by_type: dict[str, set[str]] = {}
    loaded_records: dict[Path, Any] = {}

    if not CATALOG_ROOT.exists():
        warnings.append('No catalogs/ directory found.')
    else:
        records = sorted(CATALOG_ROOT.glob('*/*.yml'))

        for manifest_path in sorted(Path('publications').glob('*/book.yml')):
            try:
                manifest = load_yaml(manifest_path)
            except Exception:
                continue
            if isinstance(manifest, dict) and manifest.get('slug'):
                publication_ids.add(str(manifest['slug']))

        for path in records:
            try:
                data = load_yaml(path)
            except Exception:
                continue
            if isinstance(data, dict):
                loaded_records[path] = data
                if path.parent.name == 'entities' and data.get('id'):
                    entity_ids.add(str(data['id']))
                if path.parent.name == 'property-index' and data.get('id'):
                    property_ids.add(str(data['id']))
                record_id = data.get('id')
                record_type = data.get('record_type')
                if record_id and record_type:
                    record_ids_by_type.setdefault(str(record_type), set()).add(str(record_id))
                if path.parent.name == 'source-documents' and record_id:
                    source_document_ids.add(str(record_id))
                if path.parent.name == 'relationships' and record_id:
                    relationship_ids.add(str(record_id))
                if path.parent.name == 'areas-of-interest' and record_id:
                    aoi_ids.add(str(record_id))

        record_ids_by_type.setdefault('entity', set()).update(entity_ids)
        record_ids_by_type.setdefault('property_index', set()).update(property_ids)
        record_ids_by_type.setdefault('property', set()).update(property_ids)
        record_ids_by_type.setdefault('source_document', set()).update(source_document_ids)
        record_ids_by_type.setdefault('relationship', set()).update(relationship_ids)
        record_ids_by_type.setdefault('area_of_interest', set()).update(aoi_ids)
        record_ids_by_type.setdefault('publication', set()).update(publication_ids)

        for path in records:
            try:
                data = load_yaml(path)
            except Exception as exc:
                errors.append(f'{path}: YAML parse error: {exc}')
                continue

            if not isinstance(data, dict):
                errors.append(f'{path}: catalog record must be a YAML mapping')
                continue

            missing = sorted(REQUIRED_TOP_LEVEL - set(data.keys()))
            if missing:
                warnings.append(f'{path}: missing recommended fields: {", ".join(missing)}')

            if path.parent.name not in {'areas-of-interest', 'property-owner-definitions'} and 'sources' not in data and 'source' not in data and 'asset' not in data:
                warnings.append(f'{path}: missing source reference; use sources: [...] when practical')

            if path.parent.name == 'property-relationships':
                if data.get('record_type') != 'property_relationship':
                    errors.append(f'{path}: property-relationship records must use record_type: property_relationship')
                facts = data.get('facts')
                if not isinstance(facts, dict):
                    errors.append(f'{path}: property-relationship facts must be a mapping')
                else:
                    if not facts.get('source_property_id'):
                        errors.append(f'{path}: property-relationship facts.source_property_id is required')
                    relationship = facts.get('relationship_type')
                    valid_relationships = {
                        'adjacent_to', 'formerly_owned', 'leased_to', 'residence_for',
                        'part_of_atlas', 'out_of_boundary_related', 'supports_stewardship_context'
                    }
                    if relationship not in valid_relationships:
                        errors.append(f'{path}: property-relationship facts.relationship_type must be one of {sorted(valid_relationships)}')
                    target = facts.get('target')
                    if not isinstance(target, dict) or not target.get('type') or not target.get('id'):
                        errors.append(f'{path}: property-relationship facts.target requires type and id')
                    elif target.get('type') not in {'property', 'publication', 'entity'}:
                        errors.append(f"{path}: property-relationship target.type must be property, publication, or entity")
                    elif target.get('type') == 'entity' and target.get('id') not in entity_ids:
                        errors.append(f"{path}: property-relationship target entity {target.get('id')!r} does not resolve to catalogs/entities/")


            if path.parent.name == 'relationships':
                if data.get('record_type') != 'relationship':
                    errors.append(f'{path}: relationship records must use record_type: relationship')
                try:
                    schema = json.loads(RELATIONSHIP_SCHEMA.read_text(encoding='utf-8'))
                    schema_errors = sorted(
                        Draft202012Validator(schema).iter_errors(data),
                        key=lambda error: list(error.absolute_path),
                    )
                    for error in schema_errors:
                        location = '.'.join(str(part) for part in error.absolute_path) or '<record>'
                        errors.append(f'{path}: relationship schema {location}: {error.message}')
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f'{path}: unable to load relationship schema: {exc}')

                relationship = data.get('relationship')
                if isinstance(relationship, dict):
                    for endpoint_name in ('source', 'target'):
                        endpoint = relationship.get(endpoint_name)
                        if not isinstance(endpoint, dict):
                            continue
                        endpoint_type = str(endpoint.get('record_type') or '')
                        endpoint_id = str(endpoint.get('id') or '')
                        scope = endpoint.get('scope', 'local')
                        if scope == 'local' and endpoint_id not in record_ids_by_type.get(endpoint_type, set()):
                            errors.append(
                                f'{path}: relationship.{endpoint_name} {endpoint_type}:{endpoint_id} '
                                'does not resolve to a local canonical record'
                            )
                        elif scope == 'unresolved':
                            warnings.append(
                                f'{path}: relationship.{endpoint_name} {endpoint_type}:{endpoint_id} is unresolved'
                            )
                    support = relationship.get('support')
                    if isinstance(support, dict):
                        for document_id in support.get('source_document_ids') or []:
                            if document_id not in source_document_ids:
                                errors.append(
                                    f'{path}: relationship support source document {document_id!r} '
                                    'does not resolve to catalogs/source-documents/'
                                )
                        for citation in support.get('citations') or []:
                            if not isinstance(citation, dict):
                                continue
                            document_id = citation.get('source_document_id')
                            if document_id and document_id not in source_document_ids:
                                errors.append(
                                    f'{path}: relationship citation source document {document_id!r} '
                                    'does not resolve to catalogs/source-documents/'
                                )

            if path.parent.name == 'property-index':
                if data.get('record_type') != 'property_index':
                    errors.append(f'{path}: property-index records must use record_type: property_index')
                facts = data.get('facts')
                if not isinstance(facts, dict):
                    errors.append(f'{path}: property-index facts must be a mapping')
                else:
                    for field in ('county', 'state', 'boundary_status'):
                        if not facts.get(field):
                            errors.append(f'{path}: property-index facts.{field} is required')
                    boundary = facts.get('boundary_status')
                    valid_boundaries = {'in_boundary', 'related', 'historical', 'out_of_boundary'}
                    if boundary and boundary not in valid_boundaries:
                        errors.append(f'{path}: property-index facts.boundary_status must be one of {sorted(valid_boundaries)}')
                    publications = facts.get('publications')
                    if publications is not None and not isinstance(publications, list):
                        errors.append(f'{path}: property-index facts.publications must be a list when present')

            if path.parent.name == 'entities':
                if data.get('record_type') != 'entity':
                    errors.append(f'{path}: entity records must use record_type: entity')
                facts = data.get('facts')
                if not isinstance(facts, dict):
                    errors.append(f'{path}: entity facts must be a mapping')
                else:
                    entity_type = facts.get('entity_type')
                    if entity_type not in VALID_ENTITY_TYPES:
                        errors.append(f'{path}: entity facts.entity_type must be one of {sorted(VALID_ENTITY_TYPES)}')
                    if not facts.get('display_name'):
                        errors.append(f'{path}: entity facts.display_name is required')
                    for field in ('aliases', 'roles', 'members', 'related_property_ids'):
                        value = facts.get(field)
                        if value is not None and not isinstance(value, list):
                            errors.append(f'{path}: entity facts.{field} must be a list when present')
                    for member_id in facts.get('members') or []:
                        if member_id not in entity_ids:
                            errors.append(f'{path}: entity member {member_id!r} does not resolve to catalogs/entities/')
                    for property_id in facts.get('related_property_ids') or []:
                        if property_id not in property_ids:
                            warnings.append(f'{path}: related property {property_id!r} does not resolve to catalogs/property-index/')
                privacy = data.get('privacy')
                if privacy is not None and not isinstance(privacy, dict):
                    errors.append(f'{path}: privacy must be a mapping when present')


            if path.parent.name == 'source-documents':
                if data.get('record_type') != 'source_document':
                    errors.append(f'{path}: source-document records must use record_type: source_document')
                try:
                    schema = json.loads(SOURCE_DOCUMENT_SCHEMA.read_text(encoding='utf-8'))
                    schema_errors = sorted(
                        Draft202012Validator(schema).iter_errors(data),
                        key=lambda error: list(error.absolute_path),
                    )
                    for error in schema_errors:
                        location = '.'.join(str(part) for part in error.absolute_path) or '<record>'
                        errors.append(f'{path}: source-document schema {location}: {error.message}')
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f'{path}: unable to load source-document schema: {exc}')

                source = data.get('source')
                if isinstance(source, dict) and source.get('path'):
                    local_path = resolve_local_source(str(source['path']))
                    if not local_path.exists():
                        errors.append(f'{path}: source.path does not exist locally: {source["path"]}')
                    elif not local_path.is_file():
                        errors.append(f'{path}: source.path is not a file: {source["path"]}')
                    else:
                        expected_size = source.get('size_bytes')
                        if isinstance(expected_size, int) and local_path.stat().st_size != expected_size:
                            errors.append(f'{path}: source.size_bytes does not match {source["path"]}')
                        expected_checksum = source.get('sha256')
                        if isinstance(expected_checksum, str) and len(expected_checksum) == 64:
                            if sha256_file(local_path) != expected_checksum:
                                errors.append(f'{path}: source.sha256 does not match {source["path"]}')

                asset = data.get('asset')
                if isinstance(asset, dict) and asset.get('uri'):
                    uri = str(asset['uri'])
                    expected_size = asset.get('size_bytes')
                    expected_checksum = asset.get('sha256')
                    try:
                        resolved_asset = resolve_verified_asset(
                            uri,
                            asset_roots,
                            expected_sha256=(
                                expected_checksum
                                if isinstance(expected_checksum, str) and len(expected_checksum) == 64
                                else None
                            ),
                            expected_size_bytes=(
                                expected_size if isinstance(expected_size, int) else None
                            ),
                            require_configured=False,
                        )
                    except AssetResolutionError as exc:
                        if exc.reason == 'missing':
                            warnings.append(f'{path}: external asset not available locally: {uri}')
                        else:
                            errors.append(f'{path}: external asset {exc.reason}: {exc}')
                    except AssetURIError as exc:
                        errors.append(f'{path}: invalid external asset URI: {exc}')
                    else:
                        if resolved_asset is None:
                            warnings.append(f'{path}: external asset not verified; workspace is not configured: {uri}')

                facts = data.get('facts')
                if isinstance(facts, dict):
                    entity_fields = (
                        'creator_entity_ids', 'sender_entity_ids', 'recipient_entity_ids',
                        'issuing_body_entity_ids',
                    )
                    for field in entity_fields:
                        for entity_id in facts.get(field) or []:
                            if entity_id not in entity_ids:
                                errors.append(f'{path}: facts.{field} entity {entity_id!r} does not resolve to catalogs/entities/')
                    for document_id in facts.get('related_document_ids') or []:
                        if document_id not in source_document_ids:
                            errors.append(f'{path}: related document {document_id!r} does not resolve to catalogs/source-documents/')

            if path.parent.name == 'operative-provisions':
                if data.get('record_type') != 'operative_provision':
                    errors.append(f'{path}: operative-provision records must use record_type: operative_provision')
                try:
                    schema = json.loads(OPERATIVE_PROVISION_SCHEMA.read_text(encoding='utf-8'))
                    schema_errors = sorted(
                        Draft202012Validator(schema).iter_errors(normalize_for_schema(data)),
                        key=lambda error: list(error.absolute_path),
                    )
                    for error in schema_errors:
                        location = '.'.join(str(part) for part in error.absolute_path) or '<record>'
                        errors.append(f'{path}: operative-provision schema {location}: {error.message}')
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f'{path}: unable to load operative-provision schema: {exc}')

                facts = data.get('facts')
                if isinstance(facts, dict):
                    authority = facts.get('authority') or {}
                    classification = authority.get('classification')
                    citations = authority.get('citations') or []
                    profiles = (facts.get('visibility') or {}).get('profiles') or []

                    if classification in {'existing_express', 'existing_contextual'} and not citations:
                        errors.append(f'{path}: existing authority requires at least one citation')
                    if classification == 'existing_contextual' and not authority.get('limitation'):
                        errors.append(f'{path}: existing_contextual authority requires authority.limitation')
                    if classification == 'mediation_only' and 'master_clean' in profiles:
                        errors.append(f'{path}: mediation_only language cannot be visible in master_clean')
                    if classification in {'interpretation', 'verification_required'} and 'master_clean' in profiles:
                        errors.append(f'{path}: {classification} language cannot be visible in master_clean')

                    for citation_index, citation in enumerate(citations):
                        if not isinstance(citation, dict):
                            continue
                        document_id = citation.get('source_document_id')
                        if document_id and document_id not in source_document_ids:
                            errors.append(
                                f'{path}: authority citation {citation_index + 1} source document '
                                f'{document_id!r} does not resolve to catalogs/source-documents/'
                            )
                        locator_type = citation.get('locator_type')
                        if locator_type == 'paragraph' and citation.get('paragraph') in (None, ''):
                            errors.append(f'{path}: paragraph citation {citation_index + 1} requires paragraph')
                        if locator_type == 'page_line':
                            if citation.get('page') in (None, '') or citation.get('line_start') is None or citation.get('line_end') is None:
                                errors.append(f'{path}: page_line citation {citation_index + 1} requires page, line_start, and line_end')
                        line_start = citation.get('line_start')
                        line_end = citation.get('line_end')
                        if isinstance(line_start, int) and isinstance(line_end, int) and line_end < line_start:
                            errors.append(f'{path}: authority citation {citation_index + 1} line_end must be greater than or equal to line_start')

            if path.parent.name == 'email-sources':
                if data.get('record_type') != 'email_source':
                    errors.append(f'{path}: email-source records must use record_type: email_source')
                try:
                    schema = json.loads(EMAIL_SOURCE_SCHEMA.read_text(encoding='utf-8'))
                    schema_errors = sorted(
                        Draft202012Validator(schema).iter_errors(normalize_for_schema(data)),
                        key=lambda error: list(error.absolute_path),
                    )
                    for error in schema_errors:
                        location = '.'.join(str(part) for part in error.absolute_path) or '<record>'
                        errors.append(f'{path}: email-source schema {location}: {error.message}')
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f'{path}: unable to load email-source schema: {exc}')
                record_id = data.get('id')
                if record_id and data.get('source_set') != record_id:
                    errors.append(f'{path}: email-source source_set must equal id')
                if record_id and path.stem != record_id:
                    errors.append(f'{path}: email-source filename stem must equal id')
                for publication_id in data.get('project_ids') or []:
                    if publication_id not in publication_ids:
                        errors.append(
                            f'{path}: email-source project_id {publication_id!r} does not resolve to publications/'
                        )

            if path.parent.name == 'source-corpora':
                if data.get('record_type') != 'source_corpus':
                    errors.append(f'{path}: source-corpus records must use record_type: source_corpus')
                try:
                    schema = json.loads(SOURCE_CORPUS_SCHEMA.read_text(encoding='utf-8'))
                    schema_errors = sorted(
                        Draft202012Validator(schema).iter_errors(normalize_for_schema(data)),
                        key=lambda error: list(error.absolute_path),
                    )
                    for error in schema_errors:
                        location = '.'.join(str(part) for part in error.absolute_path) or '<record>'
                        errors.append(f'{path}: source-corpus schema {location}: {error.message}')
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f'{path}: unable to load source-corpus schema: {exc}')
                for publication_id in data.get('publication_ids') or []:
                    if publication_id not in publication_ids:
                        errors.append(
                            f'{path}: source-corpus publication_id {publication_id!r} does not resolve to publications/'
                        )
                for property_id in data.get('property_ids') or []:
                    if property_id not in property_ids:
                        errors.append(
                            f'{path}: source-corpus property_id {property_id!r} does not resolve to catalogs/property-index/'
                        )
                email_source_ids = record_ids_by_type.get('email_source', set())
                for email_source_id in data.get('email_source_ids') or []:
                    if email_source_id not in email_source_ids:
                        errors.append(
                            f'{path}: source-corpus email_source_id {email_source_id!r} does not resolve to catalogs/email-sources/'
                        )
                for acquisition_job_id in data.get('acquisition_job_ids') or []:
                    job_path = Path('research/acquisition-queue/jobs') / f'{acquisition_job_id}.yml'
                    if not job_path.exists():
                        errors.append(
                            f'{path}: source-corpus acquisition_job_id {acquisition_job_id!r} does not resolve to research/acquisition-queue/jobs/'
                        )
                archive = data.get('archive')
                if isinstance(archive, dict):
                    relative_path = str(archive.get('relative_path') or '')
                    pure = PurePosixPath(relative_path)
                    if pure.is_absolute() or '\\' in relative_path or any(part in {'', '.', '..'} for part in pure.parts):
                        errors.append(f'{path}: source-corpus archive.relative_path must be a normalized relative POSIX path')

            extension = EXTENSION_VALIDATORS.get(path.parent.name)
            if extension:
                errors.extend(extension(path, data, {
                    'publication_ids': publication_ids, 'source_document_ids': source_document_ids,
                }))

            if path.parent.name == 'areas-of-interest':
                if data.get('record_type') != 'area_of_interest':
                    errors.append(f'{path}: area-of-interest records must use record_type: area_of_interest')
                try:
                    schema = json.loads(AREA_OF_INTEREST_SCHEMA.read_text(encoding='utf-8'))
                    schema_errors = sorted(
                        Draft202012Validator(schema).iter_errors(normalize_for_schema(data)),
                        key=lambda error: list(error.absolute_path),
                    )
                    for error in schema_errors:
                        location = '.'.join(str(part) for part in error.absolute_path) or '<record>'
                        errors.append(f'{path}: area-of-interest schema {location}: {error.message}')
                except (OSError, json.JSONDecodeError) as exc:
                    errors.append(f'{path}: unable to load area-of-interest schema: {exc}')
                provenance = data.get('provenance') or {}
                for parent_id in provenance.get('parent_aoi_ids') or []:
                    if parent_id not in aoi_ids:
                        errors.append(f'{path}: parent AOI {parent_id!r} does not resolve to catalogs/areas-of-interest/')

            if path.parent.name == 'people':
                canonical_entity_id = data.get('canonical_entity_id')
                if canonical_entity_id and canonical_entity_id not in entity_ids:
                    errors.append(f'{path}: canonical_entity_id {canonical_entity_id!r} does not resolve to catalogs/entities/')

            extraction = data.get('extraction')
            if extraction is None and path.parent.name in {'areas-of-interest', 'email-sources', 'source-corpora', 'property-owner-definitions', 'property-candidates'}:
                pass
            elif extraction is None:
                warnings.append(f'{path}: missing extraction metadata')
            elif not isinstance(extraction, dict):
                errors.append(f'{path}: extraction must be a mapping')
            else:
                status = extraction.get('status')
                if status not in VALID_EXTRACTION_STATUSES:
                    errors.append(f'{path}: extraction.status must be one of {sorted(VALID_EXTRACTION_STATUSES)}')
                source_paths = extraction.get('source_paths')
                if source_paths is not None and not isinstance(source_paths, list):
                    errors.append(f'{path}: extraction.source_paths must be a list')


        if engine_fixtures and RELATIONSHIP_FIXTURES.exists():
            try:
                relationship_schema = json.loads(RELATIONSHIP_SCHEMA.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f'{RELATIONSHIP_SCHEMA}: unable to load relationship schema: {exc}')
            else:
                fixture_validator = Draft202012Validator(relationship_schema)
                for fixture_path in sorted(RELATIONSHIP_FIXTURES.glob('*.yml')):
                    try:
                        fixture = load_yaml(fixture_path)
                    except Exception as exc:
                        errors.append(f'{fixture_path}: YAML parse error: {exc}')
                        continue
                    fixture_errors = sorted(
                        fixture_validator.iter_errors(fixture),
                        key=lambda error: list(error.absolute_path),
                    )
                    for error in fixture_errors:
                        location = '.'.join(str(part) for part in error.absolute_path) or '<record>'
                        errors.append(f'{fixture_path}: relationship fixture schema {location}: {error.message}')

        if not records:
            warnings.append('No catalog records found under catalogs/*/*.yml')

    extraction_directories = [PROCESSED_EXTRACTIONS]
    if engine_fixtures:
        extraction_directories.append(EXTRACTION_FIXTURES)
    if any(directory.exists() for directory in extraction_directories):
        try:
            extraction_schema = json.loads(EXTRACTED_FACTS_SCHEMA.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f'{EXTRACTED_FACTS_SCHEMA}: unable to load processed extraction schema: {exc}')
        else:
            extraction_validator = Draft202012Validator(extraction_schema)
            extraction_paths = [
                path
                for directory in extraction_directories
                if directory.exists()
                for path in directory.glob('*.yml')
            ]
            for extraction_path in sorted(extraction_paths):
                try:
                    extraction_record = load_yaml(extraction_path)
                except Exception as exc:
                    errors.append(f'{extraction_path}: YAML parse error: {exc}')
                    continue
                schema_errors = sorted(
                    extraction_validator.iter_errors(normalize_for_schema(extraction_record)),
                    key=lambda error: list(error.absolute_path),
                )
                for error in schema_errors:
                    location = '.'.join(str(part) for part in error.absolute_path) or '<record>'
                    errors.append(f'{extraction_path}: extraction schema {location}: {error.message}')
                if not isinstance(extraction_record, dict):
                    continue
                record_source_id = extraction_record.get('source_document_id')
                if record_source_id and record_source_id not in source_document_ids:
                    errors.append(
                        f'{extraction_path}: source_document_id {record_source_id!r} '
                        'does not resolve to catalogs/source-documents/'
                    )
                for index, assertion in enumerate(extraction_record.get('facts') or []):
                    if not isinstance(assertion, dict):
                        continue
                    assertion_id = assertion.get('id') or f'facts[{index}]'
                    if not assertion.get('assertion_type'):
                        warnings.append(
                            f'{extraction_path}: assertion {assertion_id!r} uses the legacy untyped format; '
                            'add assertion_type and citations when the record is next revised'
                        )
                    citations = assertion.get('citations') or []
                    for citation_index, citation in enumerate(citations):
                        if not isinstance(citation, dict):
                            continue
                        citation_source_id = citation.get('source_document_id')
                        if citation_source_id and citation_source_id not in source_document_ids:
                            errors.append(
                                f'{extraction_path}: assertion {assertion_id!r} citation {citation_index + 1} '
                                f'source document {citation_source_id!r} does not resolve to catalogs/source-documents/'
                            )
                        line_start = citation.get('line_start')
                        line_end = citation.get('line_end')
                        if isinstance(line_start, int) and isinstance(line_end, int) and line_end < line_start:
                            errors.append(
                                f'{extraction_path}: assertion {assertion_id!r} citation {citation_index + 1} '
                                'line_end must be greater than or equal to line_start'
                            )

    if warnings:
        print('Catalog warnings:')
        print('\n'.join(f'  - {w}' for w in warnings))

    if errors:
        print('Catalog errors:', file=sys.stderr)
        print('\n'.join(f'  - {e}' for e in errors), file=sys.stderr)
        return 1

    if CATALOG_ROOT.exists():
        print(f'Validated catalog structure under {CATALOG_ROOT}/')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
