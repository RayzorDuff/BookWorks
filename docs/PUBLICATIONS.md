# Publication manifests and build profiles

Each publication lives under `publications/<slug>/` inside its collection and is
defined by `book.yml` (validated against `shared/schemas/book.schema.json`).

## Core `book.yml` fields

| Field | Required | Purpose |
|---|---|---|
| `title` | Yes | Publication title |
| `slug` | Yes | Unique lowercase identifier within the collection |
| `version` | Yes | Publication version (independent of engine version) |
| `chapters` | Yes | Ordered list of Markdown chapter paths relative to the publication |
| `appendices` | No | Optional ordered list of appendix Markdown files |
| `outputs` | No | Enabled output formats (`html`, `docx`, `pdf`) |
| `profiles` | No | Audience-specific build profiles (e.g. `working`, `public`, `print`) |
| `default_profile` | No | Profile used when `--profile` is omitted |
| `generated_content` | No | Declarative map of generated Markdown include keys and renderers |
| `presentation` | No | Theme, cover image, cover logo, and visual styling options |
| `build_options` | No | Per-book build behavior toggles and optional `manifest_adapter` |
| `wordpress` | No | Optional web-export metadata and release-profile controls |

Starter templates live in `templates/book/book.yml`.

## Build profiles

Profiles allow one publication source to produce distinct audience editions
without duplicating manuscripts. A profile in `book.yml` can override:

- Output formats (`outputs`)
- Chapter and appendix inclusion/exclusion
- `generated_content` renderer definitions (for example, omitting private
  sections in a public profile)
- Output filename suffixes and metadata headers
- WordPress eligibility (`public_article` and `release_profiles`)

Build a specific profile from inside a collection:

```bash
make build-book BOOK=publications/river-bend-atlas BUILD_PROFILE=public
```

Aggregate builds (`make build` / `build_all_books.py`) skip publications whose
machine-local external source workspaces are intentionally unavailable in an
environment such as CI, while direct `make build-book` builds fail closed when
required sources are missing.

## Generated content markers

Chapters can embed deterministic generated tables or indexes using paired HTML
comment markers (validated by `validate_generated_content_config.py` and
`validate_generated_markers.py`). Built-in and collection-registered renderers
populate these regions during `render_book_manifest.py` without editing tracked
chapter files in place.

## External publication assets (`external-assets.yml`)

Publications that embed untracked binary assets from external workspaces can
declare `external-assets.yml` beside `book.yml`. Each entry specifies:

- `source_uri`: `bwasset://<workspace>/<relative-path>`
- `destination`: relative path inside the publication (contained within the book)
- `sha256`: required 64-character lowercase hex SHA-256 digest
- `optional`: `true` or `false` (default `false`)

Before rendering, `materialize_publication_assets.py` verifies the SHA-256
checksum and copies the asset into the publication's ignored working directory.
If an optional Canva asset changes upstream, BookWorks retains the previously
approved pinned revision rather than silently promoting unreviewed artwork.

## Build receipts and identity

Every build writes outputs to `publications/<slug>/output/` along with a
`<slug>-build-receipt.yml` recording:

- `collection_id`
- `engine_version`
- `source_revision` (Git revision when inside a repository, or `null`)
- Enabled outputs, profile metadata, and checksums
