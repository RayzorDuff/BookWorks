from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from shared.scripts.validate_email_sources import validate_email_sources


class ValidateEmailSourcesTests(unittest.TestCase):
    def _write_source(self, root: Path, source_id: str, workspace: str = 'example-records', relative: str | None = None,
                      extra: str = '') -> None:
        relative = relative or f'email/{source_id}'
        root.mkdir(parents=True, exist_ok=True)
        (root / f'{source_id}.yml').write_text(f'''id: {source_id}
record_type: email_source
title: Test
status: active
confidence: verified
provider: gmail
source_set: {source_id}
selector:
  query: 'from:test@example.org'
archive:
  workspace: {workspace}
  relative_path: {relative}
{extra}''', encoding='utf-8')

    def test_rejects_credential_like_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_source(root, 'test-source', extra='privacy:\n  notes: []\n  refresh_token: secret\n')
            errors = validate_email_sources(definition_root=root)
            self.assertTrue(any('credential-like' in error for error in errors))

    def test_rejects_duplicate_archive_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_source(root, 'one', relative='email/shared')
            self._write_source(root, 'two', relative='email/shared')
            errors = validate_email_sources(definition_root=root)
            self.assertTrue(any('duplicates email source' in error for error in errors))

    def test_local_workspace_check_accepts_existing_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            definitions = base / 'defs'
            asset_root = base / 'assets'
            asset_root.mkdir()
            config = base / '.bookworks.local.yml'
            config.write_text(f'asset_roots:\n  example-records: "{asset_root}"\n', encoding='utf-8')
            self._write_source(definitions, 'test-source')
            self.assertEqual([], validate_email_sources(definition_root=definitions, check_workspaces=True,
                                                        require_existing=True, config_path=config))

    def test_local_workspace_check_reports_missing_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            definitions = base / 'defs'
            config = base / '.bookworks.local.yml'
            config.write_text('asset_roots: {}\n', encoding='utf-8')
            self._write_source(definitions, 'test-source')
            errors = validate_email_sources(definition_root=definitions, check_workspaces=True, config_path=config)
            self.assertTrue(any('is not configured' in error for error in errors))


if __name__ == '__main__':
    unittest.main()
