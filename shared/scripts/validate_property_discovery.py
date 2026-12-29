#!/usr/bin/env python3
from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

import yaml
from jsonschema import Draft202012Validator

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from shared.property_discovery import candidate_identity_keys, ownership_history_identity_keys

OWNER_ROOT = Path("catalogs/property-owner-definitions")
CANDIDATE_ROOT = Path("catalogs/property-candidates")
OWNER_SCHEMA = Path("shared/schemas/property-owner-discovery.schema.json")
CANDIDATE_SCHEMA = Path("shared/schemas/property-candidate.schema.json")
HISTORY_ROOT = Path("catalogs/property-ownership-histories")
HISTORY_SCHEMA = Path("shared/schemas/property-ownership-history.schema.json")
PROPERTY_INDEX_ROOT = Path("catalogs/property-index")
SOURCE_ROOT = Path("catalogs/source-documents")
JOB_ROOT = Path("research/acquisition-queue/jobs")
PUBLICATION_ROOT = Path("publications")


def load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def schema_errors(path: Path, data: Any, schema: dict[str, Any]) -> list[str]:
    errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda error: list(error.absolute_path))
    result: list[str] = []
    for error in errors:
        location = ".".join(str(part) for part in error.absolute_path) or "<record>"
        result.append(f"{path}: {location}: {error.message}")
    return result


def main() -> int:
    errors: list[str] = []
    try:
        owner_schema = json.loads(OWNER_SCHEMA.read_text(encoding="utf-8"))
        candidate_schema = json.loads(CANDIDATE_SCHEMA.read_text(encoding="utf-8"))
        history_schema = json.loads(HISTORY_SCHEMA.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Property discovery validation failed: unable to load schema: {exc}", file=sys.stderr)
        return 1

    definitions: dict[str, dict[str, Any]] = {}
    owner_ids: dict[str, set[str]] = {}
    for path in sorted(OWNER_ROOT.glob("*.yml")):
        try:
            data = load_yaml(path)
        except Exception as exc:
            errors.append(f"{path}: YAML parse error: {exc}")
            continue
        errors.extend(schema_errors(path, data, owner_schema))
        if not isinstance(data, dict):
            continue
        definition_id = str(data.get("id") or "")
        if definition_id and path.stem != definition_id:
            errors.append(f"{path}: id must equal filename stem {path.stem!r}")
        if definition_id in definitions:
            errors.append(f"{path}: duplicate owner discovery definition id {definition_id!r}")
        definitions[definition_id] = data
        ids = [str(owner.get("id")) for owner in data.get("owners") or [] if isinstance(owner, dict)]
        if len(ids) != len(set(ids)):
            errors.append(f"{path}: owner ids must be unique within a definition")
        owner_ids[definition_id] = set(ids)

    source_ids = {path.stem for path in SOURCE_ROOT.glob("*.yml")}
    job_ids = {path.stem for path in JOB_ROOT.glob("*.yml")}
    publication_ids = {path.parent.name for path in PUBLICATION_ROOT.glob("*/book.yml")}
    identities: dict[tuple[str, str, str, str], Path] = {}

    for path in sorted(CANDIDATE_ROOT.glob("*.yml")):
        try:
            data = load_yaml(path)
        except Exception as exc:
            errors.append(f"{path}: YAML parse error: {exc}")
            continue
        errors.extend(schema_errors(path, data, candidate_schema))
        if not isinstance(data, dict):
            continue
        if data.get("id") and path.stem != str(data["id"]):
            errors.append(f"{path}: id must equal filename stem {path.stem!r}")
        try:
            keys = candidate_identity_keys(data)
        except ValueError as exc:
            errors.append(f"{path}: {exc}")
            keys = ()
        for key in keys:
            other = identities.get(key)
            if other and other != path:
                errors.append(f"{path}: duplicate property identity {key} already represented by {other}")
            else:
                identities[key] = path

        for match in (data.get("ownership") or {}).get("matches") or []:
            definition_id = str(match.get("owner_definition_id") or "")
            owner_id = str(match.get("owner_id") or "")
            if definition_id not in definitions:
                errors.append(f"{path}: ownership match references unknown owner definition {definition_id!r}")
            elif owner_id not in owner_ids.get(definition_id, set()):
                errors.append(f"{path}: ownership match references unknown owner {owner_id!r} in {definition_id!r}")

        provenance = data.get("provenance") or {}
        for observation in provenance.get("observations") or []:
            job_id = observation.get("acquisition_job_id")
            source_id = observation.get("source_document_id")
            if job_id not in job_ids:
                errors.append(f"{path}: provenance acquisition job {job_id!r} does not resolve")
            if source_id not in source_ids:
                errors.append(f"{path}: provenance source document {source_id!r} does not resolve")
        for publication_id in (data.get("review") or {}).get("selected_publications") or []:
            if publication_id not in publication_ids:
                errors.append(f"{path}: selected publication {publication_id!r} does not resolve")

    property_index_ids = {path.stem for path in PROPERTY_INDEX_ROOT.glob("*.yml")}
    candidate_ids = {path.stem for path in CANDIDATE_ROOT.glob("*.yml")}
    history_identities: dict[tuple[str, str, str, str], Path] = {}
    history_count = 0
    for path in sorted(HISTORY_ROOT.glob("*.yml")):
        history_count += 1
        try:
            data = load_yaml(path)
        except Exception as exc:
            errors.append(f"{path}: YAML parse error: {exc}")
            continue
        errors.extend(schema_errors(path, data, history_schema))
        if not isinstance(data, dict):
            continue
        if data.get("id") and path.stem != str(data["id"]):
            errors.append(f"{path}: id must equal filename stem {path.stem!r}")
        try:
            keys = ownership_history_identity_keys(data)
        except ValueError as exc:
            errors.append(f"{path}: {exc}")
            keys = ()
        for key in keys:
            other = history_identities.get(key)
            if other and other != path:
                errors.append(f"{path}: duplicate ownership-history identity {key} already represented by {other}")
            else:
                history_identities[key] = path
        property_data = data.get("property") or {}
        property_index_id = property_data.get("property_index_id")
        candidate_id = property_data.get("candidate_id")
        if property_index_id and property_index_id not in property_index_ids:
            errors.append(f"{path}: property_index_id {property_index_id!r} does not resolve")
        if candidate_id and candidate_id not in candidate_ids:
            errors.append(f"{path}: candidate_id {candidate_id!r} does not resolve")
        for owner in data.get("owners") or []:
            definition_id = str(owner.get("owner_definition_id") or "")
            owner_id = str(owner.get("owner_id") or "")
            if definition_id not in definitions:
                errors.append(f"{path}: owner references unknown definition {definition_id!r}")
            elif owner_id not in owner_ids.get(definition_id, set()):
                errors.append(f"{path}: owner references unknown owner {owner_id!r} in {definition_id!r}")
        for interval in data.get("intervals") or []:
            start = interval.get("valid_from")
            end = interval.get("valid_to")
            try:
                if start and end and str(start) >= str(end):
                    errors.append(f"{path}: ownership interval valid_from must precede valid_to")
            except Exception:
                pass
        evidence_rows = list(data.get("sources") or [])
        for interval in data.get("intervals") or []:
            evidence_rows.extend(interval.get("evidence") or [])
        for event in data.get("events") or []:
            evidence_rows.extend(event.get("evidence") or [])
        seen_evidence: set[tuple[str, str]] = set()
        for evidence in evidence_rows:
            source_document_id = str(evidence.get("source_document_id") or "")
            source_path = str(evidence.get("source_path") or "")
            key = (source_document_id, source_path)
            if key in seen_evidence:
                continue
            seen_evidence.add(key)
            if source_document_id and source_document_id not in source_ids:
                errors.append(f"{path}: ownership evidence source document {source_document_id!r} does not resolve")
            if source_path and not source_path.startswith("bwasset://") and not Path(source_path).is_file():
                errors.append(f"{path}: ownership evidence source path {source_path!r} does not resolve")
        for observation in (data.get("provenance") or {}).get("observations") or []:
            if observation.get("acquisition_job_id") not in job_ids:
                errors.append(f"{path}: provenance acquisition job {observation.get('acquisition_job_id')!r} does not resolve")
            if observation.get("source_document_id") not in source_ids:
                errors.append(f"{path}: provenance source document {observation.get('source_document_id')!r} does not resolve")

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(f"Property discovery validation failed with {len(errors)} error(s).", file=sys.stderr)
        return 1

    print(
        f"Validated property discovery: {len(definitions)} owner definition(s), "
        f"{len(list(CANDIDATE_ROOT.glob('*.yml')))} candidate(s), {history_count} ownership history record(s)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
