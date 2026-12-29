#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
sys.path.insert(0, str(ENGINE_ROOT))

from shared.providers.base import AcquisitionRequest, ProviderError  # noqa: E402
from shared.providers.email_source_definitions import (  # noqa: E402
    load_email_source_definition,
    provider_parameters,
)
from shared.providers.gmail import GmailProvider  # noqa: E402
from shared.providers.gmail_archive import GmailMessageArchive  # noqa: E402

ACTIONS = ("show", "preview", "acquire", "sync", "reindex", "extract-attachments", "reconcile-attachments")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Operate on a durable BookWorks Gmail source definition.")
    parser.add_argument("--source", required=True, help="catalogs/email-sources/<source>.yml identifier")
    parser.add_argument("--action", required=True, choices=ACTIONS)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def _archive(definition: dict) -> GmailMessageArchive:
    archive = definition["archive"]
    return GmailMessageArchive(
        workspace=archive["workspace"],
        relative_path=archive["relative_path"],
        source_set=definition["source_set"],
        project_ids=definition.get("project_ids") or [],
    )


def main() -> int:
    args = parse_args()
    try:
        definition = load_email_source_definition(args.source)
        if args.action == "show":
            print(yaml.safe_dump(definition, sort_keys=False).rstrip())
            return 0
        if args.action in {"preview", "acquire", "sync"}:
            operation = {
                "preview": "preview_messages",
                "acquire": "acquire_messages",
                "sync": "sync_messages",
            }[args.action]
            request = AcquisitionRequest(
                job_id=f"gmail-source-{args.action}-{definition['source_set']}",
                provider="gmail",
                operation=operation,
                parameters=provider_parameters(definition, operation=operation),
                archive_root=ROOT / "archive" / "acquisitions",
                dry_run=args.dry_run,
            )
            result = GmailProvider().execute(request)
            output = {"status": result.status, "message": result.message, **result.metadata}
        else:
            archive = _archive(definition)
            if args.action == "reindex":
                output = {"status": "completed", **archive.reindex()}
            elif args.action == "extract-attachments":
                output = {"status": "completed", **archive.extract_attachments()}
            else:
                output = {"status": "completed", **archive.reconcile_attachments(ROOT / "catalogs/source-documents")}
        print(json.dumps(output, indent=2, sort_keys=False))
        return 0
    except ProviderError as exc:
        print(f"Gmail source {args.source!r} ({args.action}) error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

