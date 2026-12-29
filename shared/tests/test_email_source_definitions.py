from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from shared.providers.base import ProviderError
from shared.providers.email_source_definitions import load_email_source_definition, provider_parameters


SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "email-source.schema.json"


class EmailSourceDefinitionTests(unittest.TestCase):
    def write(self, root: Path, text: str, name: str = "test-source.yml") -> None:
        root.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")

    def test_loads_durable_definition_and_builds_provider_parameters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write(root, """id: test-source
record_type: email_source
title: Test
status: active
confidence: verified
provider: gmail
source_set: test-source
selector:
  query: 'from:test@example.org'
archive:
  workspace: example-records
  relative_path: email/test-source
incremental: true
max_messages: 25
""")
            definition = load_email_source_definition("test-source", definition_root=root, schema_path=SCHEMA)
            params = provider_parameters(definition, operation="sync_messages")
            self.assertEqual(params["selector"]["query"], "from:test@example.org")
            self.assertEqual(params["archive"]["workspace"], "example-records")
            self.assertEqual(params["max_messages"], 25)
            self.assertTrue(params["incremental"])

    def test_rejects_filename_id_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write(root, """id: other-source
record_type: email_source
title: Test
status: active
confidence: verified
provider: gmail
source_set: other-source
selector:
  query: 'from:test@example.org'
archive:
  workspace: example-records
  relative_path: email/other-source
""")
            with self.assertRaisesRegex(ProviderError, "id must equal filename"):
                load_email_source_definition("test-source", definition_root=root, schema_path=SCHEMA)

    def test_rejects_missing_archive_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write(root, """id: test-source
record_type: email_source
title: Test
status: active
confidence: verified
provider: gmail
source_set: test-source
selector:
  query: 'from:test@example.org'
""")
            with self.assertRaisesRegex(ProviderError, "requires archive"):
                load_email_source_definition("test-source", definition_root=root, schema_path=SCHEMA)


if __name__ == "__main__":
    unittest.main()
