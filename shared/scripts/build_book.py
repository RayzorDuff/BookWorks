#!/usr/bin/env python3
from __future__ import annotations
from pathlib import Path
from datetime import datetime, timezone
import argparse, hashlib, os, re, shutil, subprocess, sys, tempfile
import yaml

try:
    from engine_context import (
        canva_settings, CollectionError, ENGINE_ROOT, collection_resource, engine_path, engine_version, enter_collection,
        collection_root, load_manifest, local_config_path, require_within,
    )
except ModuleNotFoundError:
    from shared.scripts.engine_context import (
        canva_settings, CollectionError, ENGINE_ROOT, collection_resource, engine_path, engine_version, enter_collection,
        collection_root, load_manifest, local_config_path, require_within,
    )
from asset_workspaces import load_asset_roots, resolve_asset_uri
from publication_profiles import profile_names, resolve_profile
from publication_cover import prepend_docx_cover, prepend_pdf_cover, prepend_html_cover, add_docx_toc_logo, add_html_toc_logo
from normalize_docx_tables import normalize_docx_tables
from highlight_ai_docx import highlight_ai_paragraphs
from prepare_docx_reference import build_reference
from publication_styles import load_style, style_output_basename
from canva_style_spec import load_spec
from canva_theme_art import materialize_theme_art
from canva_theme_cover import compose_cover
from canva_theme_ornaments import make_chapter_motif, decorate_docx, decorate_html
from chapter_art import chapter_images, decorate_docx_chapters, decorate_html_chapters
from chapter_background import decorate_docx_backgrounds, decorate_html_backgrounds
from optimize_embedded_html_images import optimize_html
from canva_build_provenance import canva_inputs
from publication_assets import CANVA_CACHE, image_references
from publication_pdf_checks import verify_pdf_fields
from render_paths import RenderInputs, RenderPathError, declared_file
from populate_docx_toc import populate_toc
from stamp_publication_identity import (
    latex_title_date,
    stamp_docx,
    stamp_html,
    write_latex_identity,
)

parser = argparse.ArgumentParser()
parser.add_argument('book_dir')
parser.add_argument('--profile', help='Build only this named profile; use a separate receipt')
parser.add_argument('--style', help='Optional override of the publication presentation style')
args = parser.parse_args()

collection, relative_book = enter_collection(args.book_dir)
manifest_config = load_manifest(collection)
local_config = local_config_path(collection)
canva_workspace = canva_settings(collection)['workspace']
book_dir = Path(relative_book)
book_yml = book_dir / 'book.yml'
if not book_yml.exists():
    raise SystemExit(f'Missing {book_yml}')

data = yaml.safe_load(book_yml.read_text(encoding='utf-8')) or {}


def contained(check, *values, **options):
    """Stop the build on an unsafe input; optional-art handlers must not downgrade it."""
    try:
        return check(*values, **options)
    except (RenderPathError, CollectionError) as exc:
        raise SystemExit(f'Unsafe render input: {exc}') from exc


external_assets_manifest = book_dir / 'external-assets.yml'
if external_assets_manifest.is_file():
    subprocess.check_call([
        sys.executable, str(engine_path('shared/scripts/materialize_publication_assets.py')), str(book_dir),
    ])
slug = data.get('slug') or book_dir.name
build_options = data.get('build_options') or {}
build_dir = Path('build') / slug
out_dir = book_dir / 'output'
require_within(build_dir, collection)
require_within(out_dir, collection)
build_dir.mkdir(parents=True, exist_ok=True)
out_dir.mkdir(parents=True, exist_ok=True)

pandoc = shutil.which('pandoc')
cached_canva = str(collection / CANVA_CACHE) if (collection / CANVA_CACHE).is_dir() else None
style_name = args.style or ((data.get('presentation') or {}).get('theme'))
if style_name and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', str(style_name)):
    raise SystemExit(f'Invalid presentation style name: {style_name!r}')
style_config = None
style_css = None
style_source_path = None
# Prefer an approved Canva-sourced YAML specification when available.
# Ordinary builds NEVER require network access or Canva credentials.
if style_name:
    try:
        local_cfg = yaml.safe_load(local_config.read_text(encoding='utf-8')) if local_config.is_file() else {}
        workspace = ((local_cfg or {}).get('asset_roots') or {}).get(canva_workspace) or cached_canva
        if workspace:
            source_spec = Path(workspace) / 'canva' / 'styles' / style_name / 'style-spec.yml'
            if source_spec.is_file():
                contained(require_within, source_spec, Path(workspace))
                style_config, style_css = load_spec(source_spec)
                style_source_path = source_spec
                if style_config['id'] != style_name:
                    raise ValueError('Canva style ID does not match publication theme')
                print(f'Canva style applied: {source_spec}')
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f'WARNING: Canva style spec unavailable/invalid ({exc}); using fallback', file=sys.stderr)
        style_config, style_css = None, None
if style_name and style_config is None:
    pinned = collection_resource(
        collection,
        f'styles/canva-cache/{style_name}.yml',
        f'shared/styles/canva-cache/{style_name}.yml',
    )
    if pinned is not None:
        if pinned.is_relative_to(collection):
            pinned = pinned.relative_to(collection)
        try:
            style_config, style_css = load_spec(pinned)
            style_source_path = pinned
            if style_config['id'] != style_name:
                raise ValueError('Pinned Canva style ID does not match publication theme')
            print(f'Pinned Canva style applied: {pinned}')
        except (ValueError, TypeError, KeyError, OSError) as exc:
            print(f'WARNING: pinned Canva style invalid ({exc})', file=sys.stderr)
            style_config, style_css = None, None
            style_source_path = None
if style_name and style_config is None:
    try:
        style_config = load_style(style_name)
    except (ValueError, OSError) as exc:
        print(f'WARNING: presentation style {style_name!r} unavailable ({exc}); using standard layout', file=sys.stderr)
        style_name = None
# A configured style changes appearance, never the publication artifact names.
receipt_suffix = ('-' + args.profile) if args.profile else ''
receipt_path = out_dir / f'{slug}{receipt_suffix}-build-receipt.yml'
build_date = datetime.now().astimezone().date().isoformat()
version_file = book_dir / 'VERSION'
base_version = str(
    version_file.read_text(encoding='utf-8').strip()
    if version_file.is_file()
    else (data.get('version') or 'unversioned')
).strip()


def find_soffice() -> str | None:
    configured = os.environ.get('BOOKWORKS_SOFFICE')
    candidates = [
        configured,
        shutil.which('soffice'),
        shutil.which('libreoffice'),
        '/Applications/LibreOffice.app/Contents/MacOS/soffice',
        str(Path.home() / 'Applications/LibreOffice.app/Contents/MacOS/soffice'),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def find_pdf_engine() -> str:
    configured = os.environ.get('BOOKWORKS_PDF_ENGINE')
    candidates = [
        configured,
        shutil.which('xelatex'),
        shutil.which('lualatex'),
        shutil.which('pdflatex'),
    ]
    for candidate in candidates:
        if candidate and (Path(candidate).is_file() or shutil.which(candidate)):
            return candidate
    raise RuntimeError(
        'PDF build requires a LaTeX engine; install TeX Live or set '
        'BOOKWORKS_PDF_ENGINE to a compatible executable.'
    )


def checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def git_state(root: Path) -> tuple[str | None, bool]:
    try:
        revision = subprocess.check_output(
            ['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True, stderr=subprocess.DEVNULL,
        ).strip()
        status = subprocess.check_output(
            ['git', '-C', str(root), 'status', '--porcelain'], text=True,
        ).strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None, False
    return revision, not bool(status)


def omit_reader_facing_build_identity(basename: str) -> bool:
    """Keep technical version/build IDs in receipts, not in designated outputs."""
    return basename in (build_options.get('omit_build_identity') or [])


def run_pandoc(manifest: Path, basename: str, ext: str, *, title: str, version: str) -> Path:
    target = out_dir / f'{basename}.{ext}'
    cmd = [pandoc, str(manifest), '--defaults', str(engine_path('shared/pandoc/defaults.yml')), '-o', str(target)]
    if basename in (build_options.get('omit_toc') or []):
        # Single-page outputs are not books: omit TOC in PDF/DOCX/HTML.
        cmd.append('--toc=false')
    if cover_path is not None:
        # The Canva cover already supplies the visible title and replaces Pandoc\'s title block.
        cmd.extend(['--metadata', 'title='])
    if ext == 'pdf' and not omit_reader_facing_build_identity(basename):
        if os.environ.get("BOOKWORKS_PDF_BACKEND") == "latex":
            from print_images import latex_manifest
            cmd[1] = str(latex_manifest(manifest))
            cmd.extend(["-V", "documentclass=article", "-V", "papersize=letter",
                        "-V", "classoption=titlepage", "-V", "toccolor=black",
                        "-V", "linkcolor=black",
                        "--lua-filter", str(engine_path("shared/pandoc/print_tables.lua"))])
        identity_header = manifest.parent / 'publication-identity.tex'
        write_latex_identity(
            identity_header, title=title, version=version, build_date=build_date,
        )
        if os.environ.get("BOOKWORKS_PDF_BACKEND") == "latex":
            with identity_header.open("a") as header:
                header.write(r"""\makeatletter
% Leave a full em after long numeric prefixes, including dates and 11.1.11.
\renewcommand*\l@subsection{\@dottedtocline{2}{1.5em}{3.8em}}
\renewcommand*\l@subsubsection{\@dottedtocline{3}{3.8em}{5.2em}}
\def\ps@empty{\let\@oddhead\@empty\let\@evenhead\@empty
\let\@oddfoot\@empty\let\@evenfoot\@empty}
\makeatother
\AddToHook{cmd/tableofcontents/after}{\clearpage}
""")
        cmd.extend([
            '--include-in-header', str(identity_header),
            '-V', f'date={latex_title_date(build_date, version)}',
            '--pdf-engine', find_pdf_engine(),
        ])
    if ext == 'docx' and data.get('print_layout'):
        cmd.extend(['--lua-filter', str(engine_path('shared/pandoc/print_tables.lua'))])
    if style_name and ext == 'docx':
        reference_docx = manifest.parent / f'reference-{style_name}.docx'
        build_reference(style_name, title, reference_docx, pandoc, config=style_config)
        cmd.extend(['--reference-doc', str(reference_docx)])
        if ((style_config or {}).get('docx') or {}).get('toc') is False:
            cmd.append('--toc=false')
    if style_name and ext == 'html':
        css = ((style_config or {}).get('html') or {}).get('css')
        if style_css:
            css_path = manifest.parent / 'canva-generated-style.css'
            css_path.write_text(style_css, encoding='utf-8')
            contained(RenderInputs(collection, book_dir).check_contents, css_path.resolve(), f'style {style_name}')
            cmd.extend(['--css', str(css_path)])
        elif css:
            stylesheet = collection_resource(collection, str(css))
            if stylesheet is None:
                raise FileNotFoundError(f'Style stylesheet not found in the collection or engine: {css}')
            contained(RenderInputs(collection, book_dir).check_contents, stylesheet.resolve(), f'style {style_name}')
            cmd.extend(['--css', str(stylesheet)])
    if ext == 'html':
        # The artifact must remain styled when opened directly from output/;
        # embedding also prevents a broken repository-relative CSS link.
        cmd.append('--embed-resources')
    subprocess.check_call(cmd)
    if not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError(f'Pandoc reported success but did not create {target}')
    if ext == 'docx':
        changed = normalize_docx_tables(target, print_layout=bool(data.get("print_layout")))
        if changed:
            print(f'Normalized {changed} narrow table(s) in {target}')
        highlighted = highlight_ai_paragraphs(target)
        if highlighted:
            print(f'Highlighted {highlighted} AI-assisted marking(s) in {target}')
        stamp_docx(
            target, title=(build_options.get('docx_titles') or {}).get(basename, title), version=version, build_date=build_date,
            include_build_identity=not omit_reader_facing_build_identity(basename),
        )
        if theme_motif:
            decorated = decorate_docx(target, theme_motif)
            print(f'Added Canva motif to {decorated} DOCX chapters')
        artwork_count = (decorate_docx_backgrounds if art_as_background else decorate_docx_chapters)(target, chapter_artwork)
        if artwork_count:
            print(f'Rendered {artwork_count} chapter backgrounds/illustrations in DOCX')
        toc_entries = 0 if basename in (build_options.get('omit_toc') or []) else populate_toc(target)
        if toc_entries:
            print(f'Populated {toc_entries} DOCX TOC entries for PDF rendering')
    elif ext == 'html':
        if not omit_reader_facing_build_identity(basename):
            stamp_html(target, title=title, version=version, build_date=build_date)
        artwork_count = (decorate_html_backgrounds if art_as_background else decorate_html_chapters)(target, chapter_artwork)
        if artwork_count:
            print(f'Rendered {artwork_count} chapter backgrounds/illustrations in HTML')
        if theme_motif:
            decorated = decorate_html(target, theme_motif)
            print(f'Added Canva motif to {decorated} HTML chapters')
    if cover_path and ext == 'docx':
        prepend_docx_cover(target, cover_path, full_bleed=True)
        if logo_path and (data.get('presentation') or {}).get('toc_logo'):
            add_docx_toc_logo(target, logo_path)
    elif cover_path and ext == 'html':
        prepend_html_cover(target, html_cover_path or cover_path, author=html_cover_author, date=build_date)
        if logo_path and (data.get('presentation') or {}).get('toc_logo'):
            add_html_toc_logo(target, logo_path, load_manifest(collection_root()).get('toc_logo_alt') or 'Publication logo')
    if ext == 'html':
        image_report = optimize_html(target)
        if image_report['optimized_images']:
            print(f"Optimized {image_report['optimized_images']} embedded HTML image(s) in {target}: "
                  f"saved {image_report['saved_bytes'] / 1048576:.2f} MiB")
    print(f'Wrote {target}')
    return target


def run_pdf_from_docx(basename: str, docx_target: Path | None, *, label: str) -> Path:
    target = out_dir / f'{basename}.pdf'
    soffice = find_soffice()
    if not soffice or not docx_target or not docx_target.is_file():
        raise RuntimeError(
            f'PDF build requires LibreOffice for {label}; install it with '
            '`brew install --cask libreoffice`. A nonstandard LibreOffice binary '
            'can be selected with BOOKWORKS_SOFFICE.'
        )
    with tempfile.TemporaryDirectory(prefix='bookworks-pdf-') as temporary:
        temporary_dir = Path(temporary)
        profile_dir = temporary_dir / 'profile'
        profile_dir.mkdir()
        subprocess.check_call([
            soffice, '--headless',
            f'-env:UserInstallation=file://{profile_dir.resolve()}',
            '--convert-to', 'pdf', '--outdir', str(temporary_dir),
            str(docx_target.resolve()),
        ])
        converted = temporary_dir / f'{docx_target.stem}.pdf'
        if not converted.is_file() or converted.stat().st_size == 0:
            raise RuntimeError(f'LibreOffice did not create {converted}')
        verify_pdf_fields(converted)
        shutil.move(str(converted), target)
    print(f'Wrote {target} ({label})')
    return target


def run_pdf(manifest: Path, basename: str, docx_target: Path | None, *, title: str, version: str) -> Path:
    # Prefer a single Word-to-PDF rendering path when available: this preserves
    # configured DOCX typography, and avoids missing LaTeX font metrics on CI.
    if os.environ.get("BOOKWORKS_PDF_BACKEND") != "latex" and find_soffice() and docx_target is not None and docx_target.is_file():
        return run_pdf_from_docx(basename, docx_target, label='DOCX-consistent PDF')
    if style_name and ((style_config or {}).get('pdf') or {}).get('source') == 'docx':
        print(f'Using LaTeX PDF fallback for {style_name}', file=sys.stderr)
    try:
        target = run_pandoc(manifest, basename, 'pdf', title=title, version=version)
        if cover_path:
            prepend_pdf_cover(target, cover_path)
        return target
    except subprocess.CalledProcessError:
        if os.environ.get("BOOKWORKS_PDF_BACKEND") != "latex" and find_soffice():
            return run_pdf_from_docx(basename, docx_target, label='LibreOffice fallback')
        raise RuntimeError('PDF rendering failed: install LibreOffice, or repair the configured LaTeX engine')


theme_motif = None
# Optional local assets are absent on CI; keep the receipt input defined.
archive_root = None
chapter_artwork = chapter_images(book_dir)
art_as_background = build_options.get('chapter_art_layout') == 'background'


def source_uri_path(value: str) -> Path | None:
    """Resolve `bookworks-source:<workspace>/<path>` without a machine default."""
    relative = Path(value.removeprefix('bookworks-source:'))
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('bookworks-source path must be relative and contained')
    override = os.environ.get('BOOKWORKS_SOURCE_ROOT')
    if override:
        return require_within(Path(override) / relative, Path(override))
    return resolve_asset_uri(f'bwasset://{relative.as_posix()}', load_asset_roots(local_config))


# Use archived Canva chapter assets from the source workspace when present.
# A deliberately placed local original-resolution image takes precedence.
try:
    source_cfg = yaml.safe_load(local_config.read_text(encoding='utf-8')) or {}
    archive_root = (source_cfg.get('asset_roots') or {}).get(canva_workspace) or cached_canva
    if archive_root:
        archive_dir = Path(archive_root) / 'canva' / 'chapter-art' / slug
        if archive_dir.is_dir():
            for candidate in sorted(archive_dir.glob('*.png')):
                if candidate.stem != 'cover':
                    contained(require_within, candidate, Path(archive_root))
                    chapter_artwork.setdefault(candidate.stem, candidate)
except (OSError, ValueError, TypeError) as exc:
    print(f'WARNING: chapter art archive unavailable ({exc}); building without missing art', file=sys.stderr)

# Publications may pin chapter artwork to archived sources. All images apply
# together or none do, so an edition never mixes artwork sets. No network or
# Canva calls; PDF is rendered from the illustrated DOCX.
declared_art = build_options.get('chapter_art') or {}
if declared_art:
    resolved_art = {key: source_uri_path(str(value)) for key, value in declared_art.items()}
    missing_art = [str(declared_art[key]) for key, path in resolved_art.items()
                   if path is None or not path.is_file()]
    if missing_art:
        print('WARNING: declared chapter artwork unavailable: ' + ', '.join(missing_art), file=sys.stderr)
    else:
        chapter_artwork.update(resolved_art)
        print(f'Loaded {len(resolved_art)} archived chapter images')

# Brand artwork is opt-in per publication, never inferred from a shared
# source directory. An explicit path can refer to a versioned archive asset.
pandoc_extension = collection_root() / 'shared/pandoc/print_extensions.lua'
os.environ['BOOKWORKS_PANDOC_EXT'] = str(require_within(pandoc_extension, collection_root())) if pandoc_extension.is_file() else ''
logo_path = None
logo_setting = (data.get('presentation') or {}).get('cover_logo')
if logo_setting:
    logo_value = str(logo_setting)
    if logo_value.startswith('bookworks-source:'):
        candidate = source_uri_path(logo_value)
    else:
        candidate = Path(logo_value).expanduser()
        if not candidate.is_absolute():
            candidate = book_dir / candidate
        contained(declared_file, collection, book_dir, 'presentation.cover_logo', logo_value)
        contained(require_within, candidate, collection)
    if candidate is None or not candidate.is_file():
        if (logo_value.startswith('bookworks-source:')
                and os.environ.get('BOOKWORKS_CI_ALLOW_MISSING_EXTERNAL_ART') == '1'
                and os.environ.get('GITHUB_ACTIONS') == 'true'):
            print(f'WARNING: CI rendering check without external cover logo: {candidate}', file=sys.stderr)
        else:
            raise FileNotFoundError(f'Publication cover_logo not found: {candidate or logo_value}')
    else:
        expected = (data.get('presentation') or {}).get('cover_logo_sha256')
        if expected:
            import hashlib
            actual = hashlib.sha256(candidate.read_bytes()).hexdigest()
            if actual != expected:
                raise ValueError(f'Publication cover logo checksum mismatch: {candidate}')
        logo_path = candidate
        print(f'Publication cover logo: {logo_path}')

cover_is_theme = False
theme_cover_background = None
cover_path = book_dir / str(data.get('cover_image')) if data.get('cover_image') else None
if cover_path is not None:
    contained(declared_file, collection, book_dir, 'cover_image', data['cover_image'])
    contained(require_within, cover_path, collection)
cover_path = cover_path if cover_path is not None and cover_path.is_file() else None
# Archived publication artwork may include a dedicated cover, distinct from
# the theme's default background; explicit book.yml cover still takes priority.
if cover_path is None and archive_root:
    archived_cover = Path(archive_root) / 'canva' / 'chapter-art' / slug / 'cover.png'
    if archived_cover.is_file():
        contained(require_within, archived_cover, Path(archive_root))
        cover_path = archived_cover
        cover_is_theme = True
        print(f'Canva publication cover applied: {archived_cover}')
# Explicit publication covers always win. Otherwise, use the optional Canva
# theme's art-only page as background and compose live publication metadata.
# Build remains network-free; an absent theme-art export is nonfatal.
if cover_path is None and style_name:
    local_spec = None
    try:
        local_cfg = yaml.safe_load(local_config.read_text(encoding='utf-8')) or {}
        root = ((local_cfg.get('asset_roots') or {}).get(canva_workspace)) or cached_canva
        if root:
            candidate = Path(root) / 'canva' / 'styles' / style_name / 'style-spec.yml'
            if candidate.is_file():
                contained(require_within, candidate, Path(root))
                contained(require_within, candidate.parent / f'{style_name}.pdf', Path(root))
                local_spec = candidate
        if local_spec:
            art = materialize_theme_art(local_spec, destination=build_dir / 'rendered-art')
            if art.get('cover_background'):
                theme_motif = None
                cover_is_theme = True
                theme_cover_background = art['cover_background']
                cover_path = compose_cover(
                    art['cover_background'],
                    build_dir / 'theme-cover.png',
                    title=str(data.get('title') or slug),
                    subtitle=str(data.get('subtitle') or ''),
                    author=str(data.get('author') or ''),
                    date=build_date,
                    ink_color=(yaml.safe_load(local_spec.read_text(encoding='utf-8')) or {}).get('colors', {}).get('ink', '#253C35'),
                    paper_color=(yaml.safe_load(local_spec.read_text(encoding='utf-8')) or {}).get('colors', {}).get('paper', '#F6F4EC'),
                    logo=logo_path,
                    mask_background_branding=bool((data.get("presentation") or {}).get("mask_theme_cover_branding")),
                )
                print(f'Canva theme cover composed: {cover_path}')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f'WARNING: Canva theme art unavailable ({exc}); using standard title page', file=sys.stderr)
if theme_motif is None and style_name:
    try:
        cfg = yaml.safe_load(local_config.read_text()) or {}
        root = (cfg.get('asset_roots') or {}).get(canva_workspace) or cached_canva
        if root:
            folder = Path(root) / 'canva' / 'styles' / style_name
            if (folder / (style_name + '.pdf')).is_file():
                contained(require_within, folder / (style_name + '.pdf'), Path(root))
                contained(require_within, folder / 'style-spec.yml', Path(root))
                theme_art = materialize_theme_art(folder / 'style-spec.yml', destination=build_dir / 'rendered-art')
                if theme_art.get('cover_background'):
                    theme_motif = None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f'WARNING: Cannot load theme ornaments ({exc})', file=sys.stderr)
profiles = [args.profile]
if not args.profile and data.get('build_profiles_by_default', True):
    profiles = profile_names(data) or [None]
if args.profile and args.profile not in (data.get('profiles') or {}):
    raise SystemExit('Unknown publication profile: ' + args.profile)
requested_any = False
expected_targets = []
for profile_name in profiles:
    effective = resolve_profile(data, profile_name)
    basename = effective.get('output_basename') or slug
    for ext, enabled in (effective.get('outputs', {}) or {}).items():
        if enabled:
            expected_targets.append((profile_name or 'default', out_dir / f'{basename}.{ext}'))

# A build owns its complete expected output set. Remove earlier products and the
# prior receipt before doing any work so a failed conversion cannot leave a
# stale file that looks current.
receipt_path.unlink(missing_ok=True)
for _, target in expected_targets:
    target.unlink(missing_ok=True)

if expected_targets and not pandoc:
    raise SystemExit('pandoc not found; install with: brew install pandoc')

built_artifacts = []
for profile_name in profiles:
    effective = resolve_profile(data, profile_name)
    profile_key = profile_name or 'default'
    profile_build_dir = build_dir / profile_key
    manifest = profile_build_dir / 'book.md'
    generated_dir = profile_build_dir / 'generated'
    profile_build_dir.mkdir(parents=True, exist_ok=True)
    title = str(effective.get('title') or slug)
    html_cover_path = None
    html_cover_author = str(effective.get("author") or "")
    cover_date = f"{build_date}   v{effective.get('version') or base_version}"
    # Theme art is shared, but the visible cover metadata belongs to each book profile.
    if theme_cover_background is not None:
        cover_path = compose_cover(
            theme_cover_background,
            profile_build_dir / 'theme-cover.png',
            title=title,
            subtitle=str(effective.get('subtitle') or ''),
            author=str(effective.get('author') or ''),
            date=cover_date,
            ink_color=(yaml.safe_load(local_spec.read_text(encoding='utf-8')) or {}).get('colors', {}).get('ink', '#253C35'),
            paper_color=(yaml.safe_load(local_spec.read_text(encoding='utf-8')) or {}).get('colors', {}).get('paper', '#F6F4EC'),
            logo=logo_path,
            mask_background_branding=bool((data.get("presentation") or {}).get("mask_theme_cover_branding")),
        )
        print(f'Profile-specific Canva cover composed: {cover_path}')
        html_cover_path = compose_cover(
            theme_cover_background,
            profile_build_dir / 'html-cover.png',
            title=title,
            subtitle=str(effective.get('subtitle') or ''),
            ink_color=(yaml.safe_load(local_spec.read_text(encoding='utf-8')) or {}).get('colors', {}).get('ink', '#253C35'),
            paper_color=(yaml.safe_load(local_spec.read_text(encoding='utf-8')) or {}).get('colors', {}).get('paper', '#F6F4EC'),
            logo=None,
            mask_background_branding=bool((data.get("presentation") or {}).get("mask_theme_cover_branding")),
            html_crop=True,
        )
    # Pandoc only warns about an absent image, so an edition could silently lose its maps.
    documents = [book_dir / str(name) for key in ('chapters', 'appendices') for name in effective.get(key) or []]
    inputs = RenderInputs(collection, book_dir, documents)
    for field in ('chapters', 'appendices', 'bibliography'):
        for name in effective.get(field) or []:
            contained(declared_file, collection, book_dir, field, name)
    for field in ('figure_registry', 'table_registry'):
        if effective.get(field):
            contained(declared_file, collection, book_dir, field, effective[field])
    for chapter, picture in chapter_artwork.items():
        contained(inputs.check_image, picture, f'chapter artwork {chapter}')
    absent = sorted(path for path in image_references(Path(), book_dir, documents) if not Path(path).is_file())
    if absent:
        message = f'{len(absent)} image(s) required by this edition are missing: ' + ', '.join(absent[:8])
        if (os.environ.get('BOOKWORKS_ALLOW_MISSING_ASSETS') == '1'
                or os.environ.get('BOOKWORKS_CI_ALLOW_MISSING_EXTERNAL_ART') == '1'):
            print(f'WARNING: {message}', file=sys.stderr)
        else:
            raise SystemExit(f'{message}\nRun `make assets-materialize`, or set BOOKWORKS_ALLOW_MISSING_ASSETS=1 for a draft without them.')
    profile_definition = ((data.get('profiles') or {}).get(profile_name) or {}) if profile_name else {}
    version = str(profile_definition.get('version') or base_version).strip()

    subprocess.check_call([
        sys.executable, str(engine_path('shared/scripts/render_generated_content.py')), str(book_dir),
        '--out-dir', str(generated_dir),
    ] + (['--profile', profile_name] if profile_name else []))
    manifest_cmd = [
        sys.executable, str(engine_path('shared/scripts/render_book_manifest.py')), str(book_dir),
        '--out', str(manifest), '--generated-dir', str(generated_dir),
        '--build-date', build_date,
        '--publication-version', version,
    ]
    if profile_name:
        manifest_cmd.extend(['--profile', profile_name])
    subprocess.check_call(manifest_cmd)
    if pandoc:
        # Every renderer reads this manuscript, or a copy made from it.
        contained(inputs.check_manuscript, manifest, pandoc)

    outputs = effective.get('outputs', {}) or {}
    requested = [name for name, enabled in outputs.items() if enabled]
    requested_any = requested_any or bool(requested)
    basename = effective.get('output_basename') or slug
    profile_outputs = {}
    # DOCX must precede PDF so it is available for deterministic LibreOffice
    # fallback when the TeX engine lacks a package such as soul.sty.
    for ext in ('docx', 'html'):
        if outputs.get(ext):
            profile_outputs[ext] = run_pandoc(
                manifest, basename, ext, title=title, version=version,
            )
    if outputs.get('pdf'):
        profile_outputs['pdf'] = run_pdf(
            manifest, basename, profile_outputs.get('docx'),
            title=title, version=version,
        )
    for ext, target in profile_outputs.items():
        built_artifacts.append({
            'profile': profile_key,
            'filename': target.name,
            'format': ext,
            'publication_title': title,
            'publication_version': version,
            'build_date': build_date,
            'size_bytes': target.stat().st_size,
            'sha256': checksum(target),
        })

missing = [str(target) for _, target in expected_targets if not target.is_file()]
if missing:
    raise RuntimeError('Build completed without expected output(s): ' + ', '.join(missing))

revision, clean = git_state(collection)
engine_revision, engine_clean = git_state(ENGINE_ROOT)
receipt = {
    'record_type': 'publication_build_receipt',
    'publication_id': slug,
    'publication_version': version if args.profile else base_version,
    'build_date': build_date,
    'pdf_backend': 'latex' if os.environ.get('BOOKWORKS_PDF_BACKEND') == 'latex' or not find_soffice() else 'libreoffice',
    'source_revision': revision,
    'source_tree_clean': clean,
    'collection_id': manifest_config.get('id'),
    'engine_version': engine_version(),
    'engine_revision': engine_revision,
    'engine_tree_clean': engine_clean,
    'presentation_style': style_name or 'default',
    'canva_inputs': canva_inputs(
        style_spec=style_source_path,
        chapter_images=chapter_artwork,
        cover=cover_path,
        source_root=Path(archive_root) if archive_root else None,
    ),
    'built_at': datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    'artifact_count': len(built_artifacts),
    'artifacts': sorted(built_artifacts, key=lambda item: item['filename']),
}
receipt_path.write_text(
    yaml.safe_dump(receipt, sort_keys=False, allow_unicode=True),
    encoding='utf-8',
)
print(f'Build receipt: {receipt_path}')
