from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from shared.providers.gmail_auth import (
    GMAIL_READONLY_SCOPE,
    GmailAuthError,
    GmailCredentialPaths,
    _write_private_text,
    credential_paths,
    disconnect_local,
    read_token_metadata,
    revoke,
    validate_private_paths,
)


class GmailCredentialPathTests(unittest.TestCase):
    def test_default_paths_are_outside_repo_when_home_is_external(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(
                os.environ,
                {"HOME": tmp, "XDG_CONFIG_HOME": "", "BOOKWORKS_GMAIL_CONFIG_HOME": ""},
                clear=False,
            ), patch("pathlib.Path.home", return_value=Path(tmp)):
                paths = credential_paths()
            expected_home = (Path(tmp) / ".config/bookworks/gmail").resolve(strict=False)
            self.assertEqual(paths.client_secret, expected_home / "client_secret.json")
            self.assertEqual(paths.token, expected_home / "token.json")

    def test_rejects_repo_credential_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            paths = GmailCredentialPaths(
                config_home=root / "outside",
                client_secret=root / "credentials.json",
                token=root.parent / "token.json",
            )
            with self.assertRaisesRegex(GmailAuthError, "repository"):
                validate_private_paths(paths, repo_root=root)

    def test_rejects_external_asset_workspace_credential_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            workspace = root / "google-drive-bookworks"
            paths = GmailCredentialPaths(
                config_home=root / "config",
                client_secret=root / "config/client.json",
                token=workspace / "token.json",
            )
            with self.assertRaisesRegex(GmailAuthError, "external asset workspace"):
                validate_private_paths(paths, repo_root=repo, asset_roots=[workspace])


class GmailTokenMetadataTests(unittest.TestCase):
    def test_status_never_returns_secret_token_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "token.json"
            token.write_text(json.dumps({
                "token": "ACCESS-SECRET",
                "refresh_token": "REFRESH-SECRET",
                "scopes": [GMAIL_READONLY_SCOPE],
                "expiry": "2026-08-22T20:00:00Z",
            }), encoding="utf-8")
            result = read_token_metadata(token)
            self.assertTrue(result["configured"])
            self.assertTrue(result["scope_ok"])
            self.assertTrue(result["has_refresh_token"])
            self.assertNotIn("token", result)
            self.assertNotIn("refresh_token", result)
            self.assertNotIn("ACCESS-SECRET", json.dumps(result))
            self.assertNotIn("REFRESH-SECRET", json.dumps(result))

    def test_wrong_scope_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "token.json"
            token.write_text(json.dumps({"scopes": ["https://mail.google.com/"]}), encoding="utf-8")
            result = read_token_metadata(token)
            self.assertFalse(result["scope_ok"])

    def test_private_write_uses_owner_only_permissions(self):
        if os.name == "nt":
            self.skipTest("POSIX permission-bit assertion")
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "token.json"
            _write_private_text(token, '{"token": "secret"}')
            mode = stat.S_IMODE(token.stat().st_mode)
            self.assertEqual(mode, 0o600)

    def test_disconnect_removes_local_token_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = GmailCredentialPaths(root, root / "client.json", root / "token.json")
            paths.token.write_text("{}", encoding="utf-8")
            self.assertTrue(disconnect_local(paths))
            self.assertFalse(paths.token.exists())


class GmailRevocationTests(unittest.TestCase):
    class _Credentials:
        refresh_token = "refresh-secret"
        token = "access-secret"

    class _Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc, tb):
            return False

    def test_revoke_contacts_google_and_removes_local_token_after_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = GmailCredentialPaths(root, root / "client.json", root / "token.json")
            paths.token.write_text("{}", encoding="utf-8")
            seen = {}

            def opener(request, timeout):
                seen["url"] = request.full_url
                seen["data"] = request.data.decode("ascii")
                seen["timeout"] = timeout
                return self._Response()

            with patch("shared.providers.gmail_auth.load_credentials", return_value=self._Credentials()):
                self.assertTrue(revoke(paths, opener=opener))
            self.assertEqual(seen["url"], "https://oauth2.googleapis.com/revoke")
            self.assertIn("refresh-secret", seen["data"])
            self.assertFalse(paths.token.exists())

    def test_revoke_keeps_local_token_when_google_revocation_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = GmailCredentialPaths(root, root / "client.json", root / "token.json")
            paths.token.write_text("{}", encoding="utf-8")

            def opener(request, timeout):
                raise OSError("offline")

            with patch("shared.providers.gmail_auth.load_credentials", return_value=self._Credentials()):
                with self.assertRaisesRegex(GmailAuthError, "revocation failed"):
                    revoke(paths, opener=opener)
            self.assertTrue(paths.token.exists())


if __name__ == "__main__":
    unittest.main()
