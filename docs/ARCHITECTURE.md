# Architecture and repository responsibilities

BookWorks separates **reusable publishing software** (the public engine) from
**editorial content and evidence** (independent collections).

## Repository ownership boundary

| Responsibility | Public engine (`BookWorks`) | Independent collection |
|---|---|---|
| Rendering scripts, schemas, Pandoc defaults, Lua filters, base themes | Owns | Consumes via `collection.mk` |
| Acquisition provider adapters & generic source/asset tooling | Owns | Configures jobs and workspaces |
| Synthetic examples, offline unit tests, public CI | Owns | Uses as reference |
| Publications, manuscripts, catalogs, research records, editorial approvals | Forbidden | Owns |
| Source evidence, correspondence, credentials, generated outputs | Forbidden | Stores externally outside Git |
| Collection-specific extensions (`shared/extensions/`, local themes) | Loads at runtime | Owns and maintains |
| Versioning and release history | Independent `vX.Y.Z` engine tags | Independent publication/collection versions |

Public engine CI enforces this boundary by verifying the single published root
commit (`ENGINE_ROOT_COMMIT`) and rejecting top-level collection directories
(`publications/`, `catalogs/`, `research/`, `archive/`, `migration/`,
`releases/`, `composites/`).

## Root layout in the engine

```text
BookWorks/
├── Makefile                # Engine setup, test, examples, smoke, and release targets
├── collection.mk           # Shared Makefile included by collections
├── collection_tests.py     # Generic collection test runner
├── VERSION / VERSION.yml   # Authoritative engine version metadata
├── CHANGELOG.md            # Root engine changelog (Unreleased + released versions)
├── docs/                   # Human-readable engine documentation
├── examples/               # Synthetic, self-contained collections and coverage map
├── integrations/           # Optional integration prototypes (e.g. Canva Apps SDK module)
├── shared/
│   ├── fonts/              # Bundled OFL Liberation fonts
│   ├── pandoc/             # Pandoc defaults and Lua filters
│   ├── print/              # Print specifications (e.g. lulu-letter.yml)
│   ├── providers/          # Acquisition provider adapters and registry
│   ├── schemas/            # JSON Schemas for books, catalogs, jobs, receipts
│   ├── scripts/            # CLI tools, validators, renderers, release helper
│   ├── styles/             # Default CSS and named presentation themes
│   ├── tests/              # Offline synthetic unit and regression tests
│   └── wordpress/          # Generic WordPress deployment helper
└── templates/              # Starter templates for books, chapters, catalogs
```

## Runtime context resolution

`shared/scripts/engine_context.py` resolves two distinct roots on every command:

1. **Engine root:** always the repository containing `shared/scripts/engine_context.py`.
2. **Collection root:** resolved from `BOOKWORKS_COLLECTION_ROOT`, otherwise the
   nearest `bookworks.yml` above the target book, the parent of its
   `publications/` directory, the nearest `bookworks.yml` above the current
   working directory, or the current working directory.

External sources and build artifacts live outside Git and are configured per
machine in `<collection>/.bookworks.local.yml`. A collection never falls back
to the engine's or a neighboring collection's configuration.

## Implemented safeguards and known limitations

- **Implemented:** collection isolation for chapters, appendices, catalogs,
  `build/`, `output/`, Canva manifests, and manifest adapters; engine version
  and commit pinning; duplicate publication slug rejection; single-workspace
  containment for `bwasset://` URIs.
- **Implemented:** one path policy, `shared/scripts/render_paths.py`, for every
  figure, table, cover, bibliography, logo, SVG, and stylesheet input. It checks
  the merged manuscript once, before the HTML, DOCX, LibreOffice PDF, and LaTeX
  PDF routes diverge.
- **Known limitation:** collection extensions and raw LaTeX are code; treat
  collections as trusted inputs. See
  [Security and privacy boundaries](SECURITY_AND_PRIVACY.md).
