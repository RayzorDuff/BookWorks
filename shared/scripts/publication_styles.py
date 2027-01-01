from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

try:
    from engine_context import ENGINE_ROOT, collection_root, require_within
except ModuleNotFoundError:
    from shared.scripts.engine_context import ENGINE_ROOT, collection_root, require_within

STYLE_ROOT = ENGINE_ROOT / "shared" / "styles"


def style_path(style_name: str) -> Path:
    override = collection_root() / "styles" / style_name / "style.yml"
    if override.is_file():
        require_within(override, collection_root())
        return override
    return STYLE_ROOT / style_name / "style.yml"


def load_style(style_name: str) -> dict[str, Any]:
    path = style_path(style_name)
    if not path.is_file():
        raise ValueError(f"unknown publication style {style_name!r}: missing {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if data.get("id") != style_name:
        raise ValueError(
            f"publication style {style_name!r} has mismatched id {data.get('id')!r}"
        )
    return data


def style_output_basename(base: str, style_name: str | None) -> str:
    return f"{base}-{style_name}" if style_name else base
