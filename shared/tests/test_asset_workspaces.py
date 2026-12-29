from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import yaml

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from asset_workspaces import (  # noqa: E402
    AssetURIError,
    WorkspaceConfigError,
    asset_uri,
    load_asset_roots,
    parse_asset_uri,
    resolve_asset_uri,
)


class AssetWorkspaceTests(unittest.TestCase):
    def test_valid_uri_resolves_under_configured_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            uri = asset_uri("example-records", "orders/2026/example.pdf")
            resolved = resolve_asset_uri(uri, {"example-records": root})
            self.assertEqual(resolved, root / "orders" / "2026" / "example.pdf")

    def test_symlinked_workspace_root_is_canonicalized_before_containment_check(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            real_root = base / "real-workspace"
            real_root.mkdir()
            alias_root = base / "workspace-alias"
            try:
                alias_root.symlink_to(real_root, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("directory symlinks are unavailable on this platform")
            resolved = resolve_asset_uri(
                "bwasset://example-records/email/test-set",
                {"example-records": alias_root},
            )
            self.assertEqual(resolved, (real_root / "email" / "test-set").resolve(strict=False))

    def test_missing_workspace_is_unavailable_not_an_invented_path(self) -> None:
        self.assertIsNone(resolve_asset_uri("bwasset://example-records/order.pdf", {}))

    def test_path_traversal_and_windows_absolute_paths_are_rejected(self) -> None:
        invalid = (
            "bwasset://example-records/../private.pdf",
            "bwasset://example-records/orders/./private.pdf",
            "bwasset://example-records/C:/private.pdf",
            "bwasset://example-records/orders\\private.pdf",
        )
        for uri in invalid:
            with self.subTest(uri=uri), self.assertRaises(AssetURIError):
                parse_asset_uri(uri)

    def test_duplicate_configuration_keys_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".bookworks.local.yml"
            config.write_text(
                "asset_roots:\n"
                "  example-records: /tmp/one\n"
                "  example-records: /tmp/two\n",
                encoding="utf-8",
            )
            with self.assertRaises(WorkspaceConfigError):
                load_asset_roots(config)

    def test_relative_asset_root_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".bookworks.local.yml"
            config.write_text(
                yaml.safe_dump({"asset_roots": {"example-records": "relative/path"}}),
                encoding="utf-8",
            )
            with self.assertRaises(WorkspaceConfigError):
                load_asset_roots(config)


if __name__ == "__main__":
    unittest.main()
