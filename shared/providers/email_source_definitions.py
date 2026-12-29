from __future__ import annotations

import sys
import json
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from shared.providers.base import ProviderError

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
DEFAULT_DEFINITION_ROOT = ROOT / "catalogs" / "email-sources"
DEFAULT_SCHEMA_PATH = ENGINE_ROOT / "shared" / "schemas" / "email-source.schema.json"


def load_email_source_definition(
    source_id: str,
    *,
    definition_root: Path = DEFAULT_DEFINITION_ROOT,
    schema_path: Path = DEFAULT_SCHEMA_PATH,
) -> dict[str, Any]:
    source_id = str(source_id or "").strip()
    if not source_id or "/" in source_id or "\\" in source_id or source_id in {".", ".."}:
        raise ProviderError("Email source ID must be a simple catalog identifier")
    path = definition_root / f"{source_id}.yml"
    if not path.exists():
        raise ProviderError(f"Email source definition not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, json.JSONDecodeError) as exc:
        raise ProviderError(f"Unable to load email source definition {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProviderError(f"Email source definition {path} must be a YAML mapping")
    errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda error: list(error.path))
    if errors:
        detail = "; ".join(error.message for error in errors[:5])
        raise ProviderError(f"Invalid email source definition {path}: {detail}")
    if data.get("id") != source_id:
        raise ProviderError(f"Email source definition id must equal filename stem {source_id!r}")
    if data.get("source_set") != source_id:
        raise ProviderError(f"Email source definition source_set must equal id {source_id!r}")
    if not data.get("archive"):
        raise ProviderError(f"Email source definition {source_id!r} requires archive workspace and relative_path")
    return data


def provider_parameters(definition: dict[str, Any], *, operation: str) -> dict[str, Any]:
    params = {
        "source_set": definition["source_set"],
        "project_ids": list(definition.get("project_ids") or []),
        "selector": dict(definition["selector"]),
        "thread_mode": definition.get("thread_mode", "matched_messages_only"),
        "include_spam_trash": bool(definition.get("include_spam_trash", False)),
        "archive_raw_message": bool(definition.get("archive_raw_message", True)),
        "include_attachments": bool(definition.get("include_attachments", True)),
        "incremental": bool(definition.get("incremental", False)),
        "sample_limit": int(definition.get("sample_limit", 20)),
        "max_messages": int(definition.get("max_messages", 100)),
        "archive": dict(definition["archive"]),
    }
    if operation == "sync_messages":
        params["incremental"] = True
    return params
