#!/usr/bin/env python3
from __future__ import annotations

import argparse
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
import sys
from typing import Any

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
sys.path.insert(0, str(ENGINE_ROOT))

from shared.providers.base import ProviderError  # noqa: E402
from shared.providers.email_source_definitions import (  # noqa: E402
    load_email_source_definition,
    provider_parameters,
)
from shared.providers.gmail import GmailProvider  # noqa: E402
from shared.providers.gmail_api import GmailApiClient  # noqa: E402


def _selection_for_definition(definition: dict[str, Any], client: GmailApiClient):
    params = provider_parameters(definition, operation="preview_messages")
    summary = GmailProvider.validate_parameters(params)
    selection = client.select_messages(
        params["selector"],
        include_spam_trash=summary["include_spam_trash"],
        thread_mode=summary["thread_mode"],
    )
    return params, summary, selection


def analyze_source_overlap(
    source_ids: list[str],
    *,
    client: GmailApiClient | None = None,
) -> dict[str, Any]:
    cleaned = []
    seen = set()
    for source_id in source_ids:
        source_id = str(source_id or "").strip()
        if source_id and source_id not in seen:
            cleaned.append(source_id)
            seen.add(source_id)
    if len(cleaned) < 2:
        raise ProviderError("Gmail source overlap analysis requires at least two distinct source IDs")

    client = client or GmailApiClient.from_local_credentials()
    memberships: dict[str, set[str]] = {}
    thread_memberships: dict[str, set[str]] = {}
    source_rows: list[dict[str, Any]] = []

    for source_id in cleaned:
        definition = load_email_source_definition(source_id)
        params, summary, selection = _selection_for_definition(definition, client)
        messages = set(selection.message_ids)
        threads = set(selection.thread_ids)
        memberships[source_id] = messages
        thread_memberships[source_id] = threads
        source_rows.append(
            {
                "source_id": source_id,
                "status": definition.get("status"),
                "project_ids": list(definition.get("project_ids") or []),
                "query": (definition.get("selector") or {}).get("query"),
                "thread_mode": summary["thread_mode"],
                "message_count": len(messages),
                "thread_count": len(threads),
                "list_pages": selection.list_pages,
                "selector_sources": list(selection.selector_sources),
            }
        )

    message_sources: dict[str, set[str]] = {}
    thread_sources: dict[str, set[str]] = {}
    for source_id, message_ids in memberships.items():
        for message_id in message_ids:
            message_sources.setdefault(message_id, set()).add(source_id)
    for source_id, thread_ids in thread_memberships.items():
        for thread_id in thread_ids:
            thread_sources.setdefault(thread_id, set()).add(source_id)

    pairwise = []
    for left, right in combinations(cleaned, 2):
        shared_messages = memberships[left] & memberships[right]
        shared_threads = thread_memberships[left] & thread_memberships[right]
        pairwise.append(
            {
                "left": left,
                "right": right,
                "shared_message_count": len(shared_messages),
                "shared_thread_count": len(shared_threads),
                "sample_shared_message_ids": sorted(shared_messages)[:20],
                "sample_shared_thread_ids": sorted(shared_threads)[:20],
            }
        )

    message_membership_histogram = Counter(len(v) for v in message_sources.values())
    thread_membership_histogram = Counter(len(v) for v in thread_sources.values())
    overlapping_messages = {k: v for k, v in message_sources.items() if len(v) > 1}
    overlapping_threads = {k: v for k, v in thread_sources.items() if len(v) > 1}

    return {
        "status": "completed",
        "provider": "gmail",
        "network_access": True,
        "message_content_retrieved": False,
        "attachments_retrieved": False,
        "artifacts_written": False,
        "source_count": len(cleaned),
        "sources": source_rows,
        "union_message_count": len(message_sources),
        "union_thread_count": len(thread_sources),
        "overlapping_message_count": len(overlapping_messages),
        "overlapping_thread_count": len(overlapping_threads),
        "message_membership_histogram": {
            str(k): message_membership_histogram[k] for k in sorted(message_membership_histogram)
        },
        "thread_membership_histogram": {
            str(k): thread_membership_histogram[k] for k in sorted(thread_membership_histogram)
        },
        "pairwise": pairwise,
        "sample_overlapping_messages": [
            {"gmail_message_id": message_id, "source_ids": sorted(source_ids)}
            for message_id, source_ids in sorted(overlapping_messages.items())[:50]
        ],
        "sample_overlapping_threads": [
            {"gmail_thread_id": thread_id, "source_ids": sorted(source_ids)}
            for thread_id, source_ids in sorted(overlapping_threads.items())[:50]
        ],
        "recommendation": (
            "At least one source set overlaps another. Do not acquire these draft sources independently until "
            "a canonical acquisition plan is chosen for the shared Gmail message IDs."
            if overlapping_messages
            else "No Gmail message-ID overlap was found among the selected source definitions."
        ),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare bounded Gmail source definitions by message/thread ID without retrieving message content."
    )
    parser.add_argument("--sources", nargs="+", required=True, help="Two or more catalogs/email-sources IDs")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        output = analyze_source_overlap(args.sources)
        print(json.dumps(output, indent=2, sort_keys=False))
        return 0
    except ProviderError as exc:
        print(f"Gmail source overlap error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
