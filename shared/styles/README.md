# BookWorks publication styles

Publication styles are optional presentation layers. They must not change the
publication's source facts, chapter selection, provenance, or generated-content
logic.

The normal BookWorks build remains the default. An alternate style can be
previewed explicitly:

```bash
make build-book-style \
  BOOK=publications/river-bend-atlas \
  STYLE_OVERRIDE=field-atlas
```

A styled preview writes separate output names such as:

```text
river-bend-atlas-field-atlas.docx
river-bend-atlas-field-atlas.html
river-bend-atlas-field-atlas.pdf
```

## `field-atlas`

`field-atlas` is a BookWorks-authored natural-history / field-guide treatment.
It does not copy a third-party template. For DOCX, BookWorks starts with
Pandoc's installed default `reference.docx`, preserving the style IDs Pandoc
expects, then applies tracked typography/page-layout rules from
`shared/styles/field-atlas/style.yml`.

No font files are bundled. The theme uses ordinary system font names and allows
the local office/PDF renderer to substitute when necessary.

The PDF preview intentionally comes from the styled DOCX through LibreOffice so
that the DOCX and PDF can be compared as one visual design. The first Field Atlas
preview suppresses Pandoc's dynamic DOCX table-of-contents field because headless
LibreOffice does not reliably materialize that field; chapter headings remain numbered
and start on new pages. The normal BookWorks PDF path is unchanged for ordinary builds.
