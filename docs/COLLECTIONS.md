# Engine and collection contract

## Roots

| Root | Holds | How it is found |
|---|---|---|
| Engine | code, schemas, Pandoc defaults, default themes | location of `shared/scripts/engine_context.py` |
| Collection | publications, catalogs, research, local config, `build/`, outputs | `BOOKWORKS_COLLECTION_ROOT`, else the nearest `bookworks.yml` above the book, else the parent of its `publications/`, else the nearest `bookworks.yml` above the working directory, else the working directory |
| Sources and artifacts | evidence and delivered files, outside Git | `asset_roots` and `artifact_root` in the collection's `.bookworks.local.yml` |

A collection's `Makefile` sets `ENGINE` and includes `$(ENGINE)/collection.mk`.
Commands make the collection their working directory.

## Manifest: `bookworks.yml`

| Key | Meaning |
|---|---|
| `id` | required; lowercase letters, numbers, hyphens |
| `engine.version` | optional exact engine version; a mismatch stops the command |
| `canva_workspace` | asset workspace holding Canva styles and chapter art |
| `canva_manifests` | `designs`, `chapter_art`, `beverage_art`, `page_art` manifest paths |
| `toc_logo_alt` | alternative text for a table-of-contents logo |
| `wordpress` | defaults for every book's `wordpress` block |

## `book.yml` additions

- `build_options`: `omit_toc`, `omit_build_identity`, `docx_titles`,
  `chapter_art`, `chapter_art_layout`, `manifest_adapter`.
- `wordpress`: `eyebrow`, `hero: false`, `strip_title_heading`, `qr_marker`,
  `public_article`, `release_profiles`.

## Extensions

- `shared/extensions/*.py` may define `RENDERERS` (generated-content renderers)
  and `CATALOG_VALIDATORS` (checks for one catalog directory).
- `shared/pandoc/print_extensions.lua` may return `figure(f)` and
  `header_space(label)` layout rules.
- `styles/<name>/style.yml` overrides an engine theme.
- A book's `manifest_adapter` names a Python file that may define
  `transform_include(key, content, data)` and `transform_chapter(text, data)`.

All of these execute during builds. Build only collections you trust.

## Isolation

Chapters and appendices must resolve inside the collection or the book, and
`build/` and `output/` must not resolve outside the collection, including by
symlink. Figure, table, cover, bibliography and logo paths are not yet checked.
There is no fallback to the engine's or a neighbouring collection's
configuration.

## Source URIs

`bwasset://<workspace>/<relative-path>` resolves through `asset_roots`.
`bookworks-source:<workspace>/<path>` does too, or uses `BOOKWORKS_SOURCE_ROOT`.
