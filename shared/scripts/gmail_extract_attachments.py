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

from shared.providers.base import ProviderError  # noqa: E402
from shared.providers.gmail_archive import GmailMessageArchive  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract and hash attachments from an existing Gmail .eml source archive without network access."
    )
    parser.add_argument("--source-set", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--relative-path", required=True)
    parser.add_argument("--project-id", action="append", default=[])
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        archive = GmailMessageArchive(
            workspace=args.workspace,
            relative_path=args.relative_path,
            source_set=args.source_set,
            project_ids=args.project_id,
        )
        result = archive.extract_attachments()
    except ProviderError as exc:
        print(f"Gmail attachment extraction error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"status": "completed", **result}, indent=2, sort_keys=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
