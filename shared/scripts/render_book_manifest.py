#!/usr/bin/env python3
from __future__ import annotations
from pathlib import Path
import argparse, datetime, importlib.util, re, sys
import yaml

try:
    from engine_context import collection_root, require_within
except ModuleNotFoundError:
    from shared.scripts.engine_context import collection_root, require_within
from publication_profiles import resolve_profile

parser = argparse.ArgumentParser()
parser.add_argument('book_dir')
parser.add_argument('--out', required=True)
parser.add_argument('--generated-dir', help='Directory containing generated Markdown include files')
parser.add_argument('--profile', help='Named render profile from book.yml')
parser.add_argument('--build-date', help='Build date (YYYY-MM-DD); defaults to the local current date')
parser.add_argument('--publication-version', help='Effective publication/profile version for this build')
args = parser.parse_args()

book_dir = Path(args.book_dir)
book = yaml.safe_load((book_dir / 'book.yml').read_text(encoding='utf-8')) or {}
try:
    data = resolve_profile(book, args.profile)
except KeyError as exc:
    raise SystemExit(str(exc)) from exc
generated_dir = Path(args.generated_dir) if args.generated_dir else None
build_date = args.build_date or datetime.date.today().isoformat()
publication_version = args.publication_version or data.get('version')


def load_adapter():
    """Load the optional Python adapter a publication declares for itself."""
    relative = (data.get('build_options') or {}).get('manifest_adapter')
    if not relative:
        return None
    path = (book_dir / relative).resolve()
    if not path.is_relative_to(book_dir.resolve()) or not path.is_file():
        raise SystemExit(f'manifest_adapter must be a file inside the publication: {relative}')
    spec = importlib.util.spec_from_file_location('bookworks_manifest_adapter', path)
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(module)
    return module


adapter = load_adapter()
collection = collection_root(book_dir)


def read_source(relative: str) -> tuple[Path, str]:
    path = book_dir / relative
    require_within(path, collection, book_dir)
    return path, path.read_text(encoding='utf-8')


def expand_generated_includes(text: str, chapter_path: Path) -> str:
    pattern = re.compile(r'<!--\s*BOOKWORKS_GENERATED:\s*([A-Za-z0-9_.-]+)\s*-->')

    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if data.get('audience_review') and key not in data.get('generated_content', {}):
            raise SystemExit(f'Unreviewed generated content: {key}')
        if not generated_dir:
            return f'<!-- BOOKWORKS_GENERATED: {key} -->\n\n_Generated content unavailable: no generated directory was provided._'
        include_path = generated_dir / f'{key}.md'
        if not include_path.exists():
            print(f'Warning: generated include not found for {chapter_path}: {include_path}', file=sys.stderr)
            return f'<!-- BOOKWORKS_GENERATED: {key} -->\n\n_Generated content unavailable: `{include_path}` not found._'
        content = include_path.read_text(encoding='utf-8').rstrip()
        if hasattr(adapter, 'transform_include'):
            content = adapter.transform_include(key, content, data)
        return content

    return pattern.sub(repl, text)

parts: list[str] = ['---']
for key in ['title', 'subtitle', 'author']:
    if data.get(key):
        safe = str(data[key]).replace('"', '\\"')
        parts.append(f'{key}: "{safe}"')
parts.append(f'date: "{build_date}"')
if data.get('profile_name'):
    parts.append(f'bookworks-profile: "{data["profile_name"]}"')
if publication_version:
    parts.append(f'bookworks-version: "{publication_version}"')
parts.append(f'bookworks-build-date: "{build_date}"')
parts.append(f'bookworks-audience: "{data.get("audience", "general")}"')
parts.append(f'bookworks-privacy: "{data.get("privacy", "restricted")}"')
parts.append('---\n')

def mark_ai_assisted(text: str, rel: str) -> str:
    """Mark AI-shaped prose without disturbing the chapter title or source comments."""
    if data.get('highlight_policy') != 'ai_assisted':
        return text
    marked = set(data.get('ai_assisted_files') or [])
    if rel not in marked:
        return text
    lines = text.splitlines()
    title_index = next((i for i, line in enumerate(lines) if line.startswith('# ')), None)
    if title_index is None:
        return '::: {.ai-assisted}\n' + text.rstrip() + '\n:::'
    before = lines[:title_index + 1]
    after = lines[title_index + 1:]
    return '\n'.join(before) + '\n\n::: {.ai-assisted}\n' + '\n'.join(after).strip() + '\n:::'

for rel in data.get('chapters', []) or []:
    chapter_path, source = read_source(rel)
    text = expand_generated_includes(source, chapter_path)
    if hasattr(adapter, 'transform_chapter'):
        text = adapter.transform_chapter(text, data)
    parts.append(mark_ai_assisted(text, rel))
    parts.append('\n\n')

if data.get('appendices'):
    parts.append('\n# Appendices\n')
    for rel in data.get('appendices', []) or []:
        appendix_path, source = read_source(rel)
        text = expand_generated_includes(source, appendix_path)
        parts.append(mark_ai_assisted(text, rel))
        parts.append('\n\n')

out = Path(args.out)
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text('\n'.join(parts), encoding='utf-8')
print(out)
