# Changelog

## Unreleased

### Security

- Enforce one containment policy for figure, table, cover, bibliography, logo, chapter-artwork, SVG, and stylesheet paths before any renderer runs (#8): reject traversal, unexpected absolute paths, `file:` URLs, and symlink escapes in HTML, DOCX, and both PDF routes; keep configured source workspaces usable; and report escaping images in `make validate` and `make assets-verify`.

### Fixes

- Preserve polygon transparency when a map is rasterized without `rsvg-convert` (#12): restate fill and stroke opacity in the form ImageMagick composites, keep unpainted canvas transparent, verify every fallback renderer against a synthetic translucent basemap before using it, and stop with the reason when none renders it faithfully instead of reporting success.
- Report changed provider output as changed rather than as one missing and one new file when its name contains a content hash, and do not reuse staged output from a different area of interest or run mode (#7).
- Remove promoted reconstruction output when its receipt cannot be completed, and refuse output files an adapter did not report (#7).
- Add an offline-only adapter for one known Library of Congress newspaper page (#11), tested with invented responses. It keeps the issue record, page image, and OCR as separate files with their hashes, and refuses responses that do not match the request. It is not registered and cannot contact the Library of Congress.

### Additions

- Add a bounded HTTP transport for acquisition providers (#7) that enforces byte, time, silence, request, redirect, spacing, host, and cancellation limits during a transfer, with a reviewed list of eight federal public-data providers that can use it. `make smoke` now runs through it. Live provider reconstruction remains disabled.
- Run the reviewed adapters in the staged reconstruction pilot (#7), against an offline server only: an exact, expiring, single-use approval of each request; one network budget for the whole run; receipts that record network use and the approval; and verification of staged files before and after promotion.

### Documentation

- Assess free historical newspaper and archive sources (#11) with a capability matrix, a prioritized adapter plan, and a synthetic newspaper-page example covering identifiers, page references, checksums, OCR provenance, and the line between evidence and interpretation. No archive adapter is added.

## 1.1.0 - 2026-12-31

### Fixes

- Resolve content-addressed attachments across extensionless, `.blob`, and MIME-extension variants as well as canonical Unicode (NFC/NFD) path equivalents without rewriting archives or manifests; preserve SHA-256 as the authoritative identity, use deterministic MIME-based extensions for new blobs, reject hash mismatches, ambiguous candidates, cross-workspace fallback, and unsafe paths, and add a read-only integrity audit (`validate_assets.py --audit`, `make audit-assets`).
- Align standalone engine release tooling with public CI and reviewed pull-request workflows: add standardized `Makefile` targets (`prepare-release`, `release-notes`, `release-check`, `release`, and compatibility alias `release-bookworks`), deterministic Markdown release notes generated from `CHANGELOG.md`, forbidden `releases/` path enforcement, initial versus incremental release handling, and guarded dry-run-by-default tag and GitHub release publication.

### Additions

- Add an explicitly restricted dry-run and offline synthetic-fixture provider reconstruction pilot (`shared/scripts/reconstruct_provider_data.py`) and schema (`shared/schemas/reproducibility-receipt.schema.json`) classifying records as `original`, `provider_reproducible`, `generated`, or `unresolved` with non-overridable original-evidence exclusions, full configured-workspace and exclusive-report protection, isolated temp-dir cleanup, per-output baseline verification (`verified_exact`, `changed_requires_review`, `unverified_staged`, `partial`), strict idempotency without overwrite on invalid receipts, and mandatory schema validation; live upstream execution remains disabled until providers enforce streaming transfer, timeout, and rate bounds.

### Documentation

- Audit and expand human-readable engine documentation under `docs/` with an authoritative index (`docs/README.md`) and coherent guides covering architecture, getting started, collections, publications, assets and provenance, providers and reproducibility, rendering and print preflight, testing and examples, extensions, releasing, and security/privacy boundaries; reconcile outdated example and theme commands and add automated link and command verification tests.

## 1.0.0

First standalone release of the engine: collection-scoped builds, publication
profiles, source workspaces, acquisition providers, map generation, delivery
packaging and synthetic examples.

Initial standalone engine governance and public synthetic CI release preparation.
