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
DEFAULT_CORPUS_ROOT = ROOT / "catalogs" / "source-corpora"
DEFAULT_SCHEMA_PATH = ENGINE_ROOT / "shared" / "schemas" / "source-corpus.schema.json"


def load_source_corpus_definition(
    corpus_id: str,
    *,
    corpus_root: Path = DEFAULT_CORPUS_ROOT,
    schema_path: Path = DEFAULT_SCHEMA_PATH,
) -> dict[str, Any]:
    corpus_id = str(corpus_id or "").strip()
    if not corpus_id or "/" in corpus_id or "\\" in corpus_id or corpus_id in {".", ".."}:
        raise ProviderError("Source corpus ID must be a simple catalog identifier")
    path = corpus_root / f"{corpus_id}.yml"
    if not path.exists():
        raise ProviderError(f"Source corpus definition not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, json.JSONDecodeError) as exc:
        raise ProviderError(f"Unable to load source corpus definition {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProviderError(f"Source corpus definition {path} must be a YAML mapping")
    errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda error: list(error.path))
    if errors:
        detail = "; ".join(error.message for error in errors[:5])
        raise ProviderError(f"Invalid source corpus definition {path}: {detail}")
    if data.get("id") != corpus_id:
        raise ProviderError(f"Source corpus definition id must equal filename stem {corpus_id!r}")
    return data
