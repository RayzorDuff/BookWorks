# BookWorks agent instructions

## Repository ownership

BookWorks is the public, collection-independent publishing and knowledge-stewardship engine. It owns reusable rendering, schemas, validation, acquisition providers, source and artifact tooling, templates, print production, and generic delivery packaging. Collection repositories own their publications, editorial decisions, catalog and research content, collection-specific extensions, configurations, source evidence, outputs and releases. Infrastructure and production deployment belong to their respective operators and repositories.

Route issues to the repository responsible for the underlying behavior. A reusable engine defect should be reproduced using invented inputs; a collection-specific content or source problem stays in the collection. Never import a collection's history, branches, publication files, private issue references, or identifying examples into this repository.

## Find the source of truth

- Start with [README](README.md), [documentation index](docs/README.md), [collection contract](docs/COLLECTIONS.md), [contributing](CONTRIBUTING.md), and [security](SECURITY.md).
- Engine implementation and schemas are under `shared/`; collection entry points use `collection.mk`.
- `examples/` contains synthetic collections and `examples/coverage.yml` describes exercised capabilities and limitations.
- Keep publication-specific logic in collection configuration or supported extensions, not hard-coded engine branches.

## Public repository and data boundaries

All commits, branches, issues, PRs, comments, tests, logs and examples here are public. Do not include private publication content, correspondence, source identifiers, addresses, third-party records, credentials, production URLs, configurations or personal information. Use synthetic fixtures by default; explicitly redistributable material must have documented rights. Never upload real source artifacts or generated private outputs. Do not fetch private sources or access production services for public engine development.

Respect collection isolation, path containment, source provenance, content hashes and editorial approval safeguards. Do not weaken validation or publication/print guards to make tests pass. Treat collection extensions and manifest adapters as executable code; use only trusted or synthetic collections. Report vulnerabilities through the private channel described in SECURITY.md, not public issues.

## Development and validation

Use topic branches and reviewed pull requests; do not self-merge, force-push, bypass rulesets, or modify existing tags. Preserve the published engine ancestry and root-commit CI guard. Never merge unrelated private history. Maintain synthetic-only public CI and read-only workflow permissions; no secrets, hosted private builds, or uploads of private artifacts.

Use the supported checks:

```bash
make setup
make test
make examples
git diff --check
```

Select focused regression tests for changes and require the full public CI check before merge. Add appropriate tests and coverage entries for providers or features. Network checks are explicit, bounded, and separate from deterministic offline tests. A successful synthetic build does not establish editorial approval or authorize live acquisitions, publication or deployment. Report tested revisions, checks, limitations and outstanding acceptance.

## Documentation

Use `docs/` as the primary documentation directory. Maintain a human-readable index and update authoritative guides instead of creating competing issue-specific documents or permanent agent handoffs. Keep legitimate code-adjacent READMEs, schemas and machine-readable contracts. Preserve historical facts, update affected consumers when paths move, and verify links and example commands.

## Versioning and releases

Engine versions are independent of collection and publication versions. Routine changes use Git revisions and the Unreleased section of the root CHANGELOG; do not increment versions for every change. Keep VERSION, VERSION.yml, README and release notes consistent. Only an approved release based on a reviewed, green main revision may receive an annotated `vX.Y.Z` tag. Never rewrite published tags or release assets. Do not create a top-level collection `releases/` directory; use the root changelog and approved GitHub release notes.

MPL-2.0 governs covered engine files; it does not transfer rights to collections, inputs or outputs. Preserve third-party notices and dependency licensing. Do not add unreviewed dependencies or distribute restricted assets.
