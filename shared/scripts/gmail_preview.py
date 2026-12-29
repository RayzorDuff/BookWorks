#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
sys.path.insert(0, str(ENGINE_ROOT / "shared"))

from providers.base import AcquisitionRequest, ProviderError  # noqa: E402
from providers.gmail import GmailProvider  # noqa: E402


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Preview a bounded Gmail selection without retrieving message bodies or attachments"
    )
    parser.add_argument("--query", help="Gmail search query")
    parser.add_argument("--label-ids", help="Comma-separated Gmail label IDs")
    parser.add_argument("--message-ids", help="Comma-separated Gmail message IDs")
    parser.add_argument("--thread-ids", help="Comma-separated Gmail thread IDs")
    parser.add_argument(
        "--thread-mode",
        choices=("matched_messages_only", "complete_matched_threads"),
        default="matched_messages_only",
        help="Selection policy retained for later acquisition phases",
    )
    parser.add_argument("--include-spam-trash", action="store_true")
    parser.add_argument("--sample-limit", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true", help="Validate selector without contacting Gmail")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    selector = {
        key: value
        for key, value in {
            "query": args.query,
            "label_ids": _split_csv(args.label_ids),
            "message_ids": _split_csv(args.message_ids),
            "thread_ids": _split_csv(args.thread_ids),
        }.items()
        if value
    }
    request = AcquisitionRequest(
        job_id="gmail-preview",
        provider="gmail",
        operation="preview_messages",
        parameters={
            "selector": selector,
            "thread_mode": args.thread_mode,
            "include_spam_trash": args.include_spam_trash,
            "sample_limit": args.sample_limit,
        },
        archive_root=Path(tempfile.gettempdir()),
        dry_run=args.dry_run,
    )
    try:
        result = GmailProvider().execute(request)
    except ProviderError as exc:
        print(f"Gmail preview error: {exc}", file=sys.stderr)
        return 2
    output = {"status": result.status, "message": result.message, **result.metadata}
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
