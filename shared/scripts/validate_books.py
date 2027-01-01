#!/usr/bin/env python3
from __future__ import annotations
from pathlib import Path
import argparse, json, sys
import yaml
from jsonschema import Draft202012Validator

try:
    from engine_context import engine_path, enter_collection
except ModuleNotFoundError:
    from shared.scripts.engine_context import engine_path, enter_collection
from publication_profiles import resolve_profile
from render_paths import RenderInputs, RenderPathError, declared_file, markdown_references

parser = argparse.ArgumentParser()
parser.add_argument('--book', help='Validate one book directory, e.g. publications/field-notes')
args = parser.parse_args()
_, args.book = enter_collection(args.book)

schema_path = engine_path('shared/schemas/book.schema.json')
schema = json.loads(schema_path.read_text(encoding='utf-8'))
validator = Draft202012Validator(schema)

book_paths = [Path(args.book) / 'book.yml'] if args.book else sorted(Path('publications').glob('*/book.yml'))
errors: list[str] = []
warnings: list[str] = []
seen_slugs: dict[str, Path] = {}
collection = Path.cwd()


def check_contained(yml: Path, field: str, value) -> None:
    """Declared inputs may not leave the collection, by traversal or symlink."""
    try:
        declared_file(collection, yml.parent, field, value)
    except RenderPathError as exc:
        if str(exc) not in errors:
            errors.append(str(exc))


def check_figures(yml: Path, names) -> None:
    """Report images that leave the collection before a build is attempted."""
    documents = [yml.parent / str(name) for name in names]
    inputs = RenderInputs(collection, yml.parent, documents)
    for document in documents:
        if not document.is_file() or not document.resolve().is_relative_to(collection.resolve()):
            continue
        for value in markdown_references(document.read_text(encoding='utf-8', errors='replace')):
            try:
                inputs.check(value, f'{document}: figure')
            except RenderPathError as exc:
                errors.append(str(exc))


if args.book:
    for other in sorted(Path('publications').glob('*/book.yml')):
        if other.resolve() != (Path(args.book) / 'book.yml').resolve():
            data_other = yaml.safe_load(other.read_text(encoding='utf-8')) or {}
            seen_slugs.setdefault(str(data_other.get('slug') or other.parent.name), other)

if not book_paths:
    errors.append('No book.yml files found under publications/*/')

for yml in book_paths:
    if not yml.exists():
        errors.append(f'Missing book.yml: {yml}')
        continue
    try:
        data = yaml.safe_load(yml.read_text(encoding='utf-8')) or {}
    except Exception as exc:
        errors.append(f'{yml}: YAML parse error: {exc}')
        continue

    for e in sorted(validator.iter_errors(data), key=lambda e: list(e.path)):
        loc = '/'.join(map(str, e.path)) or '(root)'
        errors.append(f'{yml}: {loc}: {e.message}')

    base = yml.parent
    for field in ['chapters', 'appendices', 'bibliography']:
        for rel in data.get(field, []) or []:
            target = base / rel
            # Bibliography may also point to repo-level references.
            repo_target = Path(rel)
            if not target.exists() and not repo_target.exists():
                errors.append(f'{yml}: {field} entry not found: {rel}')
            check_contained(yml, field, rel)

    output_basenames: dict[str, str] = {}
    for profile_name in (data.get('profiles') or {}):
        try:
            profile = resolve_profile(data, profile_name)
        except KeyError as exc:
            errors.append(f'{yml}: {exc}')
            continue
        basename = profile.get('output_basename')
        if basename in output_basenames:
            errors.append(
                f'{yml}: profiles {output_basenames[basename]!r} and {profile_name!r} '
                f'use the same output_basename {basename!r}'
            )
        else:
            output_basenames[str(basename)] = profile_name
        for field in ['chapters', 'appendices', 'bibliography']:
            for rel in profile.get(field, []) or []:
                target = base / rel
                repo_target = Path(rel)
                if not target.exists() and not repo_target.exists():
                    errors.append(f'{yml}: profile {profile_name} {field} entry not found: {rel}')
                check_contained(yml, field, rel)

        profile_files = set((profile.get('chapters') or []) + (profile.get('appendices') or []))
        for rel in profile.get('ai_assisted_files') or []:
            if rel not in profile_files:
                errors.append(
                    f'{yml}: profile {profile_name} ai_assisted_files entry is not rendered: {rel}'
                )

        audience = profile.get('audience')
        flags = profile.get('profile_flags') or {}
        if audience == 'court' and flags.get('include_attorney_strategy'):
            errors.append(f'{yml}: court profile {profile_name} cannot include attorney strategy')
        if audience == 'court' and flags.get('include_mediation_only'):
            errors.append(f'{yml}: court profile {profile_name} cannot include mediation-only material')

        review = profile.get('audience_review')
        if review:
            review_file = base / review.get('review_file', '')
            check_contained(yml, 'review_file', review.get('review_file', ''))
            if not review_file.is_file():
                errors.append(f'{yml}: profile {profile_name} audience review file not found: {review.get("review_file")}')
            reviewed_chapters = review.get('reviewed_chapters') or []
            if reviewed_chapters != (profile.get('chapters') or []):
                errors.append(f'{yml}: profile {profile_name} chapters differ from audience_review.reviewed_chapters')
            allowed_generated = set(review.get('allowed_generated_content') or [])
            actual_generated = set((profile.get('generated_content') or {}).keys())
            if actual_generated != allowed_generated:
                errors.append(f'{yml}: profile {profile_name} generated content differs from audience review allowlist')

    for field in ['figure_registry', 'table_registry']:
        rel = data.get(field)
        if rel and not (base / rel).exists():
            errors.append(f'{yml}: {field} not found: {rel}')
        if rel:
            check_contained(yml, field, rel)

    if data.get('cover_image'):
        check_contained(yml, 'cover_image', data['cover_image'])
    logo = (data.get('presentation') or {}).get('cover_logo')
    if logo and not str(logo).startswith('bookworks-source:'):
        check_contained(yml, 'presentation.cover_logo', logo)
    rendered = [data, *(data.get('profiles') or {}).values()]
    check_figures(yml, dict.fromkeys(name for part in rendered if isinstance(part, dict)
                                     for field in ('chapters', 'appendices') for name in part.get(field) or []))

    slug = data.get('slug')
    identity = str(slug or yml.parent.name)
    if '/' in identity or identity in ('.', '..'):
        errors.append(f'{yml}: slug must be a plain name: {identity!r}')
    if identity in seen_slugs:
        errors.append(f'{yml}: slug {identity!r} is already used by {seen_slugs[identity]}')
    seen_slugs.setdefault(identity, yml)
    if slug and slug != yml.parent.name:
        warnings.append(f'{yml}: slug "{slug}" differs from folder name "{yml.parent.name}"')

    for rel in data.get('chapters', []) or []:
        chapter = base / rel
        if chapter.exists() and not chapter.read_text(encoding='utf-8').strip():
            warnings.append(f'{yml}: chapter is empty: {rel}')

if warnings:
    print('Warnings:')
    print('\n'.join(f'  - {w}' for w in warnings))

if errors:
    print('Errors:', file=sys.stderr)
    print('\n'.join(f'  - {err}' for err in errors), file=sys.stderr)
    sys.exit(1)

print(f'Validated {len(book_paths)} publication(s).')
