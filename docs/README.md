# BookWorks documentation

BookWorks is a standalone, collection-independent publishing and
knowledge-stewardship engine. Publication collections live in separate
repositories or directories with their own content, sources, access controls,
and release versions.

## Start here

- [Project overview and prerequisites](../README.md)
- [Architecture and repository responsibilities](ARCHITECTURE.md) — public engine versus private collections, roots, isolation boundaries, and current status.
- [Getting started and installation](GETTING_STARTED.md) — prerequisites, local setup, tests, and synthetic examples.
- [Engine and collection contract](COLLECTIONS.md) — roots, `bookworks.yml`, engine pinning, local configuration, and `collection.mk` targets.

## Core guides

- [Publication manifests and build profiles](PUBLICATIONS.md) — `book.yml`, profiles, outputs, build options, generated content, and receipts.
- [Source workspaces, provenance, and attachments](ASSETS_AND_PROVENANCE.md) — `bwasset://` URIs, external storage, SHA-256 content-addressed attachment portability, and read-only integrity audits.
- [Acquisition providers and reproducibility](PROVIDERS_AND_REPRODUCIBILITY.md) — provider contracts, queue jobs, adding jurisdictions, and the staged reconstruction pilot.
- [Historical newspapers and public archives](HISTORICAL_ARCHIVES.md) — which free archives have a usable API, what their terms allow, and how to record evidence, OCR, and interpretation.
- [Document rendering and print preflight](RENDERING_AND_PRINT.md) — HTML/DOCX/PDF rendering, styles, composite volumes, print preflight, and Canva style prototype limits.
- [Testing and synthetic examples](TESTING_AND_EXAMPLES.md) — offline unit tests, synthetic collections, `examples/coverage.yml`, and optional bounded smoke checks.
- [Extending the engine](EXTENDING.md) — collection renderers, catalog validators, Lua print filters, theme overrides, and manifest adapters.

## Maintenance, releases, and governance

- [Versioning and release preparation](RELEASING.md) — `make prepare-release`, `make release-notes`, `make release-check`, guarded `make release`, and exact operator commands.
- [Security and privacy boundaries](SECURITY_AND_PRIVACY.md) — public/private separation, containment safeguards, CI ancestry guards, licensing, and vulnerability reporting.
- [Contributing](../CONTRIBUTING.md) — test expectations, review workflow, and contribution guidelines.
- [Agent instructions](../AGENTS.md) — repository ownership, public boundaries, and development rules.
- [Synthetic examples](../examples/README.md) and [coverage map](../examples/coverage.yml).
- [Changelog](../CHANGELOG.md), [Security](../SECURITY.md), [License](../LICENSE), and [third-party notices](../THIRD_PARTY_NOTICES.md).

## Feature status summary

| Area | Status | Notes |
|---|---|---|
| Collection-scoped HTML/DOCX/PDF builds & profiles | Implemented | Requires `pandoc` and LibreOffice or XeLaTeX/LuaLaTeX |
| External source workspaces & `bwasset://` containment | Implemented | Verified resolution across extension and canonical Unicode variants |
| Read-only asset & attachment integrity audit | Implemented | `validate_assets.py --audit` / `make audit-assets` |
| Publication asset archiving & materialization | Implemented | `assets-inventory`, `assets-archive`, `assets-materialize`, `assets-verify` |
| Composite volumes & print preflight | Implemented | Requires XeLaTeX for print-ready PDFs; synthetic print example included |
| Acquisition provider registry & offline dry runs | Implemented | 28 registered providers; live checks are explicit and bounded |
| Staged provider data/imagery reconstruction | Restricted pilot | Dry-run and offline fixtures only, including approved bounded runs of eight reviewed adapters; live execution disabled |
| Historical archive adapters | Proposed | None exist; manual and `public-document` intake work today |
| Standalone engine release workflow | Implemented | Standardized Make targets, deterministic notes, dry-run default publish |
| Canva visual style extraction | Prototype | Read-only in-editor collector + local importer; no automated OAuth sync |

For local production builds, use the owning collection's configuration and
operating instructions; never copy private source materials, credentials, or
publication outputs into this public repository.
