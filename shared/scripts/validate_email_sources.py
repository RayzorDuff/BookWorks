#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import sys
from typing import Any

import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[2]
if str(ENGINE_ROOT / "shared" / "scripts") not in sys.path:
    sys.path.append(str(ENGINE_ROOT / "shared" / "scripts"))
from engine_context import collection_root  # noqa: E402

ROOT = collection_root()
sys.path.insert(0, str(ENGINE_ROOT))

from shared.providers.base import ProviderError
from shared.providers.email_source_definitions import (
    DEFAULT_DEFINITION_ROOT,
    load_email_source_definition,
)
from shared.scripts.asset_workspaces import DEFAULT_CONFIG, load_asset_roots

FORBIDDEN_KEYS = {
    'access_token', 'refresh_token', 'client_secret', 'client_id',
    'token', 'oauth_token', 'oauth_client_secret',
}


def _walk(value: Any, path: str = ''):
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f'{path}.{key}' if path else str(key)
            yield child_path, key, child
            yield from _walk(child, child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            child_path = f'{path}[{index}]'
            yield from _walk(child, child_path)


def validate_email_sources(*, definition_root: Path = DEFAULT_DEFINITION_ROOT, check_workspaces: bool = False,
                           require_existing: bool = False, config_path: Path = DEFAULT_CONFIG) -> list[str]:
    errors: list[str] = []
    seen_archive_targets: dict[tuple[str, str], str] = {}
    roots = load_asset_roots(config_path) if check_workspaces else {}

    for path in sorted(definition_root.glob('*.yml')):
        source_id = path.stem
        try:
            raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        except (OSError, yaml.YAMLError) as exc:
            errors.append(f'Unable to load email source definition {path}: {exc}')
            continue
        if isinstance(raw, dict):
            for field_path, key, child in _walk(raw):
                if str(key).lower() in FORBIDDEN_KEYS:
                    errors.append(f'{path}: forbidden credential-like field {field_path!r}')
                if isinstance(child, str) and child.startswith(('file://', '/', '~/', 'C:\\')):
                    errors.append(f'{path}: durable source definitions may not contain local absolute paths ({field_path})')

        try:
            definition = load_email_source_definition(source_id, definition_root=definition_root)
        except ProviderError as exc:
            errors.append(str(exc))
            continue

        archive = definition['archive']
        workspace = archive['workspace']
        relative_path = archive['relative_path']
        pure = PurePosixPath(relative_path)
        if pure.is_absolute() or '\\' in relative_path or any(part in {'', '.', '..'} for part in pure.parts):
            errors.append(f'{path}: archive.relative_path must be a normalized relative POSIX path')

        target = (workspace, relative_path)
        prior = seen_archive_targets.get(target)
        if prior and prior != source_id:
            errors.append(f'{path}: archive target duplicates email source {prior!r}')
        else:
            seen_archive_targets[target] = source_id

        if check_workspaces:
            root = roots.get(workspace)
            if root is None:
                errors.append(f'{path}: workspace {workspace!r} is not configured in {config_path}')
            elif require_existing and not root.exists():
                errors.append(f'{path}: configured workspace does not exist locally: {root}')

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description='Validate durable BookWorks email-source definitions.')
    parser.add_argument('--check-workspaces', action='store_true', help='Require each logical workspace in local config.')
    parser.add_argument('--require-existing', action='store_true', help='Also require configured workspace directories to exist.')
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args()

    errors = validate_email_sources(check_workspaces=args.check_workspaces,
                                    require_existing=args.require_existing,
                                    config_path=args.config)
    if errors:
        for error in errors:
            print(f'ERROR: {error}')
        return 1
    count = len(list(DEFAULT_DEFINITION_ROOT.glob('*.yml')))
    suffix = ' with local workspace checks' if args.check_workspaces else ''
    print(f'Validated {count} email source definition(s){suffix}.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
