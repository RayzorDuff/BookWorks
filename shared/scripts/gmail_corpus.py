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

from shared.providers.base import ProviderError  # noqa: E402
from shared.providers.gmail_archive import GmailMessageArchive  # noqa: E402
from shared.providers.gmail_corpus import GmailCorpusCoordinator, load_gmail_corpus  # noqa: E402

ACTIONS = ("show", "preview", "acquire", "reindex", "extract-attachments", "reconcile-attachments")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Operate on a canonical multi-source Gmail corpus.")
    parser.add_argument("--corpus", required=True, help="catalogs/source-corpora/<corpus>.yml identifier")
    parser.add_argument("--action", required=True, choices=ACTIONS)
    return parser.parse_args()


def _archive(corpus: dict) -> GmailMessageArchive:
    archive = corpus["archive"]
    return GmailMessageArchive(
        workspace=archive["workspace"],
        relative_path=archive["relative_path"],
        source_set=corpus["id"],
        project_ids=corpus.get("publication_ids") or [],
    )


def main() -> int:
    args = parse_args()
    try:
        corpus = load_gmail_corpus(args.corpus)
        if args.action == "show":
            print(yaml.safe_dump(corpus, sort_keys=False).rstrip())
            return 0
        if args.action == "preview":
            output = GmailCorpusCoordinator().preview(corpus)
        elif args.action == "acquire":
            output = GmailCorpusCoordinator().acquire(corpus, extract_attachments=True)
        else:
            archive = _archive(corpus)
            if args.action == "reindex":
                output = {"status": "completed", **archive.reindex()}
            elif args.action == "extract-attachments":
                output = {"status": "completed", **archive.extract_attachments()}
            else:
                output = {"status": "completed", **archive.reconcile_attachments(ROOT / "catalogs/source-documents")}
        print(json.dumps(output, indent=2, sort_keys=False))
        return 0
    except ProviderError as exc:
        print(f"Gmail corpus error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
