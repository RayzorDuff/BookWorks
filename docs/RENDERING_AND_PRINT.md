# Document rendering, styles, and print preflight

BookWorks turns Markdown chapters, generated content, and YAML manifests into
HTML, DOCX, PDF, and print-production packages while preserving source
provenance and layout safeguards.

## Standard publication rendering (`build_book.py`)

1. `render_book_manifest.py` assembles chapters, appendices, generated-content
   includes, and any publication `manifest_adapter` into `build/<slug>/book.md`.
2. `materialize_publication_assets.py` verifies and materializes any declared
   `external-assets.yml` entries.
3. Pandoc (external executable, using `shared/pandoc/defaults.yml` and Lua
   filters `ai_assisted.lua`, `full_page_figures.lua`, `print_tables.lua`)
   produces requested outputs:
   - **HTML:** styled with `shared/styles/book.css` or a named theme, with
     embedded-image optimization (`optimize_embedded_html_images.py`).
   - **DOCX:** built with `prepare_docx_reference.py`, normalized tables
     (`normalize_docx_tables.py`), TOC population (`populate_docx_toc.py`),
     and optional AI-assisted callout styling (`highlight_ai_docx.py`).
   - **PDF:** converted via LibreOffice by default for general/styled previews,
     or via XeLaTeX when `BOOKWORKS_PDF_BACKEND=latex` is set.
4. `stamp_publication_identity.py` and `publication_pdf_checks.py` inspect
   outputs and record the build receipt (`<slug>-build-receipt.yml`).

PDF reading, inspection, and drawing use `pypdf`, `pypdfium2`, `ReportLab`,
and `Pillow` (see [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)).
PyMuPDF is not used by the public engine.

## Presentation styles and themes

Themes live under `shared/styles/<theme>/` in the engine and can be overridden
by `<collection>/styles/<theme>/style.yml`. Preview an alternate theme from
inside a collection:

```bash
make build-book-style BOOK=publications/river-bend-atlas STYLE_OVERRIDE=field-atlas
```

See [shared/styles/README.md](../shared/styles/README.md) for theme authoring
details.

### Canva visual style extraction (prototype)

`integrations/canva-app/collect_style_evidence.ts` and
`shared/scripts/canva_visual_style_import.py` provide a read-only in-editor
evidence collector and local importer. This is a **prototype**, not an
automated OAuth Canva sync. See
[integrations/canva-app/README.md](../integrations/canva-app/README.md) for
current boundaries.

## Map rasterization and transparency

Parcel and overview maps are composed as SVG, with translucent polygons over
the imagery, and rasterized by `shared/scripts/convert_svg_to_png.py`. It uses
the first renderer that can draw the map faithfully:

| Renderer | Host | Transparency |
|---|---|---|
| `rsvg-convert` (librsvg) | Linux, macOS (`brew install librsvg`) | Reference renderer; install this where possible |
| ImageMagick (`magick` / `convert`) | Linux, macOS | Its built-in SVG renderer ignores `fill-opacity` and `stroke-opacity`, so the engine restates them as `rgba()` paint first; group `opacity` is refused |
| CairoSVG | any, if installed separately | Used when the check below passes; not an engine dependency |
| Quick Look (`qlmanage`) | macOS only | Used when the check below passes; an unpainted canvas becomes white |

Before a fallback draws an SVG that uses transparency, it must composite a
small synthetic basemap correctly with the same kinds of transparency. A
fallback that fails is skipped, and if none is left the command stops with the
reason for each and leaves no PNG. Masks, filters, translucent gradient stops,
and transparency set in a `<style>` block are not checked, so those need
`rsvg-convert`. An SVG without transparency skips the check.

## Print production, composite volumes, and preflight

Print-ready volumes use XeLaTeX (`BOOKWORKS_PDF_BACKEND=latex`) together with
print specifications such as `shared/print/lulu-letter.yml`:

- `make composite` — assemble composite volumes from component publications
  (`build_composite.py`).
- `make manuscript-check` — rebuild and preflight print manuscripts with
  XeLaTeX (`print_production.py --check-manuscripts --build`).
- `make print-package PRINT_DIR=/path/to/out [PRINT_BOOK=...]` — generate
  print-ready interior and cover packages (`print_production.py`,
  `paperback_cover.py`).
- `make print-preflight PRINT_DIR=/path/to/out` — verify page count, trim
  geometry, margins, embedded fonts, transparency flattening, and image DPI
  using `pypdf` and `pypdfium2`.
- `make release-editions SET=<name> [JOBS=1]` — build a defined publication
  edition set (`release_editions.py`).

### Print backend requirements and limitations

- LibreOffice-generated PDFs do **not** satisfy BookWorks print-production
  preflight rules; print targets require XeLaTeX.
- `examples/print-collection/run.py` exercises composite assembly, paperback
  cover generation, and preflight checks offline using synthetic PDFs drawn
  with ReportLab. Real print acceptance remains an operator responsibility
  outside synthetic CI.
