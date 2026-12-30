# Minimal example collection

An invented, self-contained collection showing the layout the engine expects.
It needs no private data, credentials or source workspaces. Building needs
`pandoc`.

From the engine directory:

```bash
make validate-collection COLLECTION=examples/minimal-collection
make build-collection COLLECTION=examples/minimal-collection
```

Or run any `collection.mk` target directly against this collection:

```bash
make -C examples/minimal-collection -f ../../collection.mk ENGINE=../.. list
make -C examples/minimal-collection -f ../../collection.mk ENGINE=../.. build-book BOOK=publications/field-notes
```

Outputs and the build receipt are written to
`publications/field-notes/output/` inside the collection.

## Optional settings

In `bookworks.yml`: `engine.version` requires an exact engine version, and
`canva_workspace` names the asset workspace holding Canva styles.

A collection can override an engine theme with `styles/<name>/style.yml`.

A book can set `build_options`: `omit_toc` and `omit_build_identity` (lists of
output basenames), `docx_titles`, `chapter_art`, `chapter_art_layout`, and
`manifest_adapter` (a Python file inside the book, which runs during builds).
