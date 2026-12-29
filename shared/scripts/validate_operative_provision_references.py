#!/usr/bin/env python3
"""Validate operative-provision links to canonical source documents."""

from pathlib import Path
import sys

import yaml


ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
PROVISIONS = ROOT / "catalogs/operative-provisions"
SOURCE_DOCUMENTS = ROOT / "catalogs/source-documents"


def load_yaml(path):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def source_index(source_documents_dir):
    by_id = {}
    errors = []
    for path in sorted(Path(source_documents_dir).glob("*.yml")):
        record = load_yaml(path)
        source_id = record.get("id")
        if not source_id:
            continue
        if source_id in by_id:
            errors.append(f"{path}: duplicate source-document id: {source_id}")
        else:
            by_id[source_id] = path.resolve()
    return by_id, errors


def referenced_catalog_paths(record):
    references = []
    for source in record.get("sources") or []:
        if isinstance(source, dict) and source.get("path"):
            references.append(str(source["path"]))
    extraction = record.get("extraction") or {}
    for source_path in extraction.get("source_paths") or []:
        references.append(str(source_path))
    return references


def validate(provisions_dir=PROVISIONS, source_documents_dir=SOURCE_DOCUMENTS, root=ROOT):
    source_ids, errors = source_index(source_documents_dir)
    root = Path(root).resolve()

    for provision_path in sorted(Path(provisions_dir).glob("*.yml")):
        record = load_yaml(provision_path)
        if record.get("record_type") != "operative_provision":
            continue

        canonical_ids = set()
        for raw_path in referenced_catalog_paths(record):
            path = Path(raw_path)
            resolved = path.resolve() if path.is_absolute() else (root / path).resolve()
            try:
                catalog_relative = resolved.relative_to((root / "catalogs/source-documents").resolve())
            except ValueError:
                continue
            if not resolved.is_file():
                errors.append(f"{provision_path}: source path does not exist: {raw_path}")
                continue
            source_record = load_yaml(resolved)
            source_id = source_record.get("id")
            if not source_id:
                errors.append(f"{provision_path}: source path has no id: {catalog_relative}")
            else:
                canonical_ids.add(str(source_id))

        facts = record.get("facts") or {}
        authority = facts.get("authority") or {}
        citations = authority.get("citations") or []
        if not citations:
            errors.append(f"{provision_path}: facts.authority.citations must not be empty")
        for citation in citations:
            if not isinstance(citation, dict):
                continue
            source_id = citation.get("source_document_id")
            if source_id not in source_ids:
                errors.append(
                    f"{provision_path}: citation does not resolve to a canonical source document: {source_id}"
                )
            if canonical_ids and source_id not in canonical_ids:
                errors.append(
                    f"{provision_path}: citation {source_id} is absent from sources/extraction source_paths"
                )
    return errors


def main():
    errors = validate()
    if errors:
        print("Operative-provision reference errors:")
        for error in errors:
            print(f"  - {error}")
        return 1
    count = len(list(PROVISIONS.glob("*.yml")))
    print(f"Validated source references for {count} operative provision(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
