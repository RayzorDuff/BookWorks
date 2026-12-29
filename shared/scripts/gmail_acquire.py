#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
sys.path.insert(0, str(ENGINE_ROOT))

from shared.providers.base import AcquisitionRequest, ProviderError  # noqa: E402
from shared.providers.gmail import GmailProvider  # noqa: E402


def split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Acquire a bounded Gmail source set as immutable raw .eml files."
    )
    parser.add_argument("--source-set", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--relative-path", required=True)
    parser.add_argument("--project-id", action="append", default=[])
    parser.add_argument("--query")
    parser.add_argument("--label-ids")
    parser.add_argument("--message-ids")
    parser.add_argument("--thread-ids")
    parser.add_argument(
        "--thread-mode",
        choices=("matched_messages_only", "complete_matched_threads"),
        default="matched_messages_only",
    )
    parser.add_argument("--max-messages", type=int, default=100)
    parser.add_argument("--include-spam-trash", action="store_true")
    parser.add_argument("--incremental", action="store_true", help="Initialize Gmail history state for later gmail-sync runs")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    selector = {
        "query": args.query,
        "label_ids": split_csv(args.label_ids),
        "message_ids": split_csv(args.message_ids),
        "thread_ids": split_csv(args.thread_ids),
    }
    selector = {key: value for key, value in selector.items() if value}
    parameters = {
        "source_set": args.source_set,
        "project_ids": args.project_id,
        "selector": selector,
        "thread_mode": args.thread_mode,
        "include_spam_trash": args.include_spam_trash,
        "archive_raw_message": True,
        "include_attachments": True,
        "incremental": args.incremental,
        "max_messages": args.max_messages,
        "archive": {
            "workspace": args.workspace,
            "relative_path": args.relative_path,
        },
    }
    request = AcquisitionRequest(
        job_id=f"gmail-{args.source_set}",
        provider="gmail",
        operation="acquire_messages",
        parameters=parameters,
        archive_root=ROOT / "archive" / "acquisitions",
        dry_run=args.dry_run,
    )
    try:
        result = GmailProvider().execute(request)
    except ProviderError as exc:
        print(f"Gmail acquisition error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({
        "status": result.status,
        "message": result.message,
        **result.metadata,
    }, indent=2, sort_keys=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
