from __future__ import annotations

from copy import deepcopy
from typing import Any


PROFILE_FLAG_DEFAULTS = {
    "include_authority_notes": False,
    "include_interpretations": False,
    "include_verification_flags": False,
    "include_mediation_only": False,
    "include_attorney_strategy": False,
    "include_authority_appendix": False,
}


def profile_names(book: dict[str, Any]) -> list[str]:
    profiles = book.get("profiles") or {}
    return list(profiles) if profiles else []


def resolve_profile(book: dict[str, Any], name: str | None) -> dict[str, Any]:
    """Return an effective manifest without permitting inline content forks."""
    effective = deepcopy(book)
    effective["profile_name"] = name
    effective["profile_flags"] = dict(PROFILE_FLAG_DEFAULTS)

    if name is None:
        effective["output_basename"] = book.get("slug")
        effective["audience"] = "general"
        return effective

    profiles = book.get("profiles") or {}
    if name not in profiles:
        raise KeyError(f"unknown publication profile: {name}")

    profile = profiles[name] or {}
    for field in (
        "title", "subtitle", "version", "privacy", "outputs", "chapters",
        "appendices", "bibliography", "generated_content", "audience_review",
        "ai_assisted_files",
    ):
        if field in profile:
            effective[field] = deepcopy(profile[field])

    effective["output_basename"] = profile.get("output_basename") or f'{book.get("slug")}-{name}'
    effective["audience"] = profile.get("audience") or "general"
    effective["profile_flags"].update(profile.get("flags") or {})
    effective["highlight_policy"] = profile.get("highlight_policy") or "none"
    return effective
