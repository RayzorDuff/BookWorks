# Extending BookWorks

Keep publication- and collection-specific logic out of the public engine core.
Core scripts must never branch on a publication slug or collection name.

## Collection extension points

Collections can extend engine behavior without modifying engine code:

### 1. Generated-content renderers (`shared/extensions/*.py`)

A Python module in `<collection>/shared/extensions/` may export a `RENDERERS`
mapping (`{renderer_name: callable}`) loaded by
`shared/scripts/collection_extensions.py` during `render_generated_content.py`.
See `examples/property-atlas/shared/extensions/well_summary.py` for a working
synthetic example.

### 2. Catalog validators (`shared/extensions/*.py`)

A module in `<collection>/shared/extensions/` may export `CATALOG_VALIDATORS`
mapping a catalog directory name under `catalogs/` to a validation function
invoked by `validate_catalogs.py`.

### 3. Per-publication manifest adapters (`book.yml` -> `build_options.manifest_adapter`)

A book may name a Python file **inside its own publication directory** that
defines `transform_include(key, content, data)` and/or
`transform_chapter(text, data)`. Paths escaping the publication directory are
rejected.

### 4. Print Lua layout hooks (`shared/pandoc/print_extensions.lua`)

A collection may provide `shared/pandoc/print_extensions.lua` returning
`figure(f)` and `header_space(label)` callbacks for print layout refinement.

### 5. Theme overrides (`styles/<theme>/style.yml`)

A collection can override an engine theme by placing `styles/<theme>/style.yml`
(and optional CSS/assets) in the collection root.

## Trust boundary for extensions

Collection extensions, Lua filters, and manifest adapters execute arbitrary
code during builds. Build only collections you trust; see
[Security and privacy boundaries](SECURITY_AND_PRIVACY.md).

## Contributing reusable features to the engine

When adding a reusable capability (provider, validator, renderer, schema, or
CLI script) to the public engine:

1. Work on a topic branch and open a reviewed pull request.
2. Add synthetic offline regression tests in `shared/tests/`.
3. Update `examples/coverage.yml` (and add a synthetic example if adding a
   provider or major feature).
4. Update the relevant authoritative guide in `docs/` and add a concise entry
   under `## Unreleased` in `CHANGELOG.md`.
5. Run `make setup`, `make test`, `make examples`, and `git diff --check`.
6. Follow [CONTRIBUTING.md](../CONTRIBUTING.md) and MPL-2.0 licensing rules in
   [LICENSE](../LICENSE) and [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
