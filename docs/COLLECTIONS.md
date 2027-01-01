# Engine and collection contract

## Roots

| Root | Holds | How it is found |
|---|---|---|
| Engine | code, schemas, Pandoc defaults, default themes | location of `shared/scripts/engine_context.py` |
| Collection | publications, catalogs, research, local config, `build/`, outputs | `BOOKWORKS_COLLECTION_ROOT`, else the nearest `bookworks.yml` above the book, else the parent of its `publications/`, else the nearest `bookworks.yml` above the working directory, else the working directory |
| Sources and artifacts | evidence and delivered files, outside Git | `asset_roots`, `artifact_root` / `artifact_roots`, and `artifact_fallback_roots` in the collection's `.bookworks.local.yml` |

## Minimal collection setup

Create a separate directory (typically its own Git repository) with:

1. `bookworks.yml`:

   ```yaml
   id: example-collection
   engine:
     version: 1.0.0
   ```

2. `Makefile` (two lines):

   ```make
   ENGINE ?= ../BookWorks
   include $(ENGINE)/collection.mk
   ```

3. Optional `.bookworks.local.yml` (gitignored, machine-local paths):

   ```yaml
   asset_roots:
     example-sources: /absolute/path/to/external-sources
   artifact_roots:
     example-collection: /absolute/path/to/external-artifacts
   artifact_fallback_roots:
     - /absolute/path/to/readonly-previous-archive
   ```

If a collection needs private Python packages that do not belong in the public
engine, place them in `requirements-private.txt` at the collection root.
`collection.mk` automatically creates a collection-local `.venv/` installing
both the engine's `requirements.txt` and the collection's
`requirements-private.txt` so private dependencies never enter the engine
environment.

## Manifest: `bookworks.yml`

| Key | Meaning |
|---|---|
| `id` | required; lowercase letters, numbers, and hyphens (`^[a-z0-9]+(?:-[a-z0-9]+)*$`) |
| `engine.version` | optional exact engine version (`VERSION`); a mismatch stops the command |
| `engine.commit` | optional exact 40-character engine Git commit SHA; a mismatch stops the command |
| `canva_workspace` | asset workspace holding Canva styles and chapter art (default `canva`) |
| `canva_manifests` | `designs`, `chapter_art`, `beverage_art`, `page_art` manifest paths (must remain inside the collection) |
| `toc_logo_alt` | alternative text for a table-of-contents logo |
| `wordpress` | defaults for every book's `wordpress` block |

## Collection Make targets (`collection.mk`)

Run these inside a collection directory (or via `make -C <collection> -f <engine>/collection.mk ENGINE=<engine> <target>`):

| Target | Purpose |
|---|---|
| `make help` | List engine targets and any collection-specific `COLLECTION_TARGETS` |
| `make setup` | Prepare Python environment (engine `.venv`, or collection `.venv` when `requirements-private.txt` exists) |
| `make doctor` | Check local Python, Pandoc, PDF renderer, and configured paths |
| `make list` | Discover publications in the collection |
| `make check-source-assets` | Reject unapproved original source binaries in protected Git directories |
| `make validate-assets` | Strictly verify all external source assets referenced in `catalogs/source-documents/` |
| `make audit-assets` | Run a read-only integrity audit with actionable diagnostics across external assets |
| `make validate` | Run source-asset, book manifest, chapter number, generated-content, marker, and catalog validators |
| `make test` | Run generic collection checks (`collection_tests.py`) |
| `make build` | Run `validate`, then build all buildable publications (`build_all_books.py`) |
| `make build-book BOOK=publications/<slug> [BUILD_PROFILE=<name>]` | Build one publication strictly |
| `make build-book-style BOOK=publications/<slug> STYLE_OVERRIDE=<theme>` | Build a styled preview for one publication |
| `make assets-inventory / assets-archive / assets-materialize / assets-verify` | Manage untracked publication imagery in the collection artifact archive |
| `make composite / print-package / print-preflight / manuscript-check` | Build and preflight print-production volumes (uses XeLaTeX) |
| `make release-editions SET=<name>` | Build a configured publication edition set |
| `make clean` | Remove `build/` and generated files under `publications/*/output/` |

## `book.yml` collection additions

- `build_options`: `omit_toc`, `omit_build_identity`, `docx_titles`,
  `chapter_art`, `chapter_art_layout`, `manifest_adapter`.
- `wordpress`: `eyebrow`, `hero: false`, `strip_title_heading`, `qr_marker`,
  `public_article`, `release_profiles`.

See [Publication manifests and build profiles](PUBLICATIONS.md) for full details.

## Extensions

- `shared/extensions/*.py` may define `RENDERERS` (generated-content renderers)
  and `CATALOG_VALIDATORS` (checks for one catalog directory).
- `shared/pandoc/print_extensions.lua` may return `figure(f)` and
  `header_space(label)` layout rules.
- `styles/<name>/style.yml` overrides an engine theme.
- A book's `manifest_adapter` names a Python file inside the publication that
  may define `transform_include(key, content, data)` and
  `transform_chapter(text, data)`.

All of these execute during builds. Build only collections you trust.

## Isolation

- Chapters, appendices, catalogs, Canva manifests, and manifest adapters must
  resolve inside the collection (or publication, for adapters).
- `build/` and `output/` must not resolve outside the collection, including via
  symlink.
- Publication slugs must be unique within a collection.
- There is no fallback to the engine's or a neighboring collection's
  configuration.
- Figures, covers, logos, bibliographies, and figure and table registries are
  resolved before any renderer runs. Traversal, unexpected absolute paths,
  `file:` URLs, and symlinks that leave the allowed roots stop the build.

| Input | May resolve inside |
|---|---|
| Images and other files referenced by chapters, generated content, raw HTML or LaTeX, SVG, or CSS | the collection, or a workspace listed in `asset_roots` (or `BOOKWORKS_SOURCE_ROOT`) |
| `cover_image`, `presentation.cover_logo`, `bibliography`, `figure_registry`, `table_registry`, chapters, appendices | the collection |
| External files | `external-assets.yml`, or `bookworks-source:` for `cover_logo` and `chapter_art` |

`make validate` reports these early from a quick scan of the Markdown. The build
repeats the check on Pandoc's parse of the complete manuscript, and that result
decides. `BOOKWORKS_ALLOW_MISSING_ASSETS=1` permits an absent image, never an
unsafe one.

## Source URIs

- `bwasset://<workspace>/<relative-path>` resolves strictly within the single
  named workspace in `asset_roots`.
- `bookworks-source:<workspace>/<path>` resolves through `asset_roots`, or uses
  `BOOKWORKS_SOURCE_ROOT`.
