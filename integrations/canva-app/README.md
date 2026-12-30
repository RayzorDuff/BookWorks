# Canva visual style extraction (prototype)

**Status:** BookWorks has a validated importer and an in-editor *read-only*
Canva Design Editing API evidence collection module. It is **not yet a complete
automatic visual Canva -> BookWorks sync**.

Canva's external Connect API can export PDFs and retrieve design metadata,
but cannot return arbitrary editable element typography. The Design Editing
API is available to apps *inside* Canva. Its rich text can expose font sizes,
colors and font references; the portable font-family mapping and semantic
assignment ("body", "heading1", etc.) remain necessary.

The element collector is `collect_style_evidence.ts`. It is a TypeScript
module to include in a Canva Apps SDK starter; it is **not** a deployed app
or a command callable by BookWorks OAuth. It reads all supported pages without
calling `sync()` or modifying the design.

## Required next integration pieces

1. Create and register a private Canva app containing the module; add a
   user-initiated Export BookWorks Styles button (or an authenticated server
   bridge) to transmit the returned JSON evidence.
2. Designate semantic role samples inside the existing Site Atlas visual
   guide. The collector gathers raw evidence; it does not guess which text
   elements represent body/headings.
3. Map Canva's `fontRef` identifiers to verified font family names; don't
   infer font families from dimensions or PDF pixels.
4. Convert the evidenced role samples to the stable JSON schema below,
   write it to an approved local file, and run the importer.
5. Verify changed Canva colors/font sizes alter BookWorks generated HTML/DOCX,
   and offline builds still use last-approved cache.

The validation boundary is:

```bash
.venv/bin/python shared/scripts/canva_visual_style_import.py \
  --input /path/to/approved-site-atlas-style-elements.json \
  --out "$BOOKWORKS_SOURCES/canva/styles/<style>/style-spec.yml"
make build-book-style BOOK=publications/field-notes STYLE_OVERRIDE=<style>
```

The input is a normalized, reviewed mapping with fields:
`schema: bookworks-canva-elements-v1`, `style_id`, `palette` of six
named HEX values, `page.margins_in`, and `elements` providing unique
semantic `role`, `font_family`, `font_size`, and `color` for at least
`body`, `heading1`, `heading2`, `heading3`.

Do not upload private BookWorks manuscript content to Canva. Only design
tokens and the approved style illustrations are required.

Documentation: https://www.canva.dev/docs/apps/design-editing/
