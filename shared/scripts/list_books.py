#!/usr/bin/env python3
import argparse
from pathlib import Path
import yaml

try:
    from engine_context import enter_collection, registered_collections
except ModuleNotFoundError:
    from shared.scripts.engine_context import enter_collection, registered_collections


def list_books(prefix: str = '') -> None:
    books = sorted(Path('publications').glob('*/book.yml'))
    if not books:
        print(prefix + 'No books found under publications/*/book.yml')
    for book_yml in books:
        data = yaml.safe_load(book_yml.read_text(encoding='utf-8')) or {}
        title = data.get('title', '(untitled)')
        status = data.get('status', 'unknown')
        outputs = data.get('outputs', {}) or {}
        enabled = ','.join(k for k, v in outputs.items() if v) or 'none'
        print(f'{prefix}{book_yml.parent}  —  {title} [{status}] outputs={enabled}')


parser = argparse.ArgumentParser(description='List publications in one or all registered collections.')
parser.add_argument('--registry', type=Path, help='Local config with workspace.publication_roots')
args = parser.parse_args()

if args.registry:
    import os
    for name, root in registered_collections(args.registry.resolve()).items():
        os.chdir(root)
        list_books(prefix=f'{name}:')
else:
    enter_collection()
    list_books()
