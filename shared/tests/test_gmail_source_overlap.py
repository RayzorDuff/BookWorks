from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from shared.providers.gmail_api import GmailSelection
from shared.scripts.gmail_source_overlap import analyze_source_overlap


class FakeClient:
    def __init__(self, selections):
        self.selections = selections

    def select_messages(self, selector, *, include_spam_trash=False, thread_mode="matched_messages_only"):
        key = selector.get("query")
        return self.selections[key]


class GmailSourceOverlapTests(unittest.TestCase):
    def _write_source(self, root: Path, source_id: str, query: str, thread_mode: str = "matched_messages_only"):
        root.mkdir(parents=True, exist_ok=True)
        (root / f"{source_id}.yml").write_text(
            f'''id: {source_id}
record_type: email_source
title: {source_id}
status: draft
confidence: high
provider: gmail
source_set: {source_id}
project_ids:
- example-publication
selector:
  query: {query!r}
thread_mode: {thread_mode}
archive:
  workspace: property-shared
  relative_path: email/{source_id}
''',
            encoding="utf-8",
        )

    def test_reports_exact_message_and_thread_overlap_without_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_source(root, "source-one", "query-one")
            self._write_source(root, "source-two", "query-two")
            selections = {
                "query-one": GmailSelection(messages=(("m1", "t1"), ("m2", "t2")), list_pages=1, selector_sources=("query",)),
                "query-two": GmailSelection(messages=(("m2", "t2"), ("m3", "t3")), list_pages=1, selector_sources=("query",)),
            }
            client = FakeClient(selections)
            with mock.patch("shared.scripts.gmail_source_overlap.load_email_source_definition") as loader:
                def load(source_id):
                    import yaml
                    return yaml.safe_load((root / f"{source_id}.yml").read_text(encoding="utf-8"))
                loader.side_effect = load
                result = analyze_source_overlap(["source-one", "source-two"], client=client)

            self.assertEqual(3, result["union_message_count"])
            self.assertEqual(3, result["union_thread_count"])
            self.assertEqual(1, result["overlapping_message_count"])
            self.assertEqual(1, result["overlapping_thread_count"])
            self.assertEqual(1, result["pairwise"][0]["shared_message_count"])
            self.assertEqual(["m2"], result["pairwise"][0]["sample_shared_message_ids"])
            self.assertFalse(result["message_content_retrieved"])
            self.assertFalse(result["artifacts_written"])
            self.assertIn("Do not acquire", result["recommendation"])

    def test_reports_disjoint_sources(self):
        selections = {
            "query-one": GmailSelection(messages=(("m1", "t1"),), list_pages=1, selector_sources=("query",)),
            "query-two": GmailSelection(messages=(("m2", "t2"),), list_pages=1, selector_sources=("query",)),
        }
        definitions = {
            "source-one": {
                "id": "source-one", "record_type": "email_source", "provider": "gmail", "source_set": "source-one",
                "selector": {"query": "query-one"}, "archive": {"workspace": "property-shared", "relative_path": "email/source-one"},
            },
            "source-two": {
                "id": "source-two", "record_type": "email_source", "provider": "gmail", "source_set": "source-two",
                "selector": {"query": "query-two"}, "archive": {"workspace": "property-shared", "relative_path": "email/source-two"},
            },
        }
        with mock.patch("shared.scripts.gmail_source_overlap.load_email_source_definition", side_effect=lambda sid: definitions[sid]):
            result = analyze_source_overlap(["source-one", "source-two"], client=FakeClient(selections))
        self.assertEqual(0, result["overlapping_message_count"])
        self.assertIn("No Gmail message-ID overlap", result["recommendation"])


if __name__ == "__main__":
    unittest.main()
