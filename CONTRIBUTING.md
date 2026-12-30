# Contributing

1. `make setup`, then `make test` and `make examples`. Both run offline and need
   no credentials or private data.
2. Every new provider, renderer, integration or major feature includes a
   synthetic (or explicitly redistributable) example, a regression test and a
   row in `examples/coverage.yml`. `make test` fails if a registered provider or
   operation has no row.
3. Fixtures are invented. Do not add real people, addresses, parcels, email
   headers, account numbers, credentials or production endpoints.
4. Live network checks go in `make smoke` only, with explicit selectors, result
   and byte limits and timeouts. Deterministic tests never touch the network.
5. Core code never branches on a publication name. Put publication behavior in
   `book.yml`, `bookworks.yml` or a collection's `shared/extensions/`.

## Adding a jurisdiction

Add the adapter under `shared/providers/`, register it in `registry.py`, add a
fixture and a test, and add its operations to `examples/coverage.yml` with the
limitations of the live service.

Changes to files covered by MPL-2.0 that you distribute stay under MPL-2.0.
The license does not require you to submit them upstream; contributions are welcome.

## Review and documentation

Use a topic branch and pull request; the engine CI check must pass before the maintainer merges. Do not self-merge or bypass repository rules. Keep examples and issue reports public-safe. Follow [AGENTS.md](AGENTS.md), and maintain the [documentation index](docs/README.md) with clear, human-readable guides. Report checks, known limitations and any required operator acceptance.

## Releases

Routine development updates the `Unreleased` section of [CHANGELOG.md](CHANGELOG.md).
Formal engine releases are independent of publication versions and use the
standardized targets in the root `Makefile` (see [docs/RELEASING.md](docs/RELEASING.md)):

- `make prepare-release VERSION=x.y.z [RELEASE_DATE=YYYY-MM-DD] [DRY_RUN=1]`
- `make release-notes VERSION=x.y.z`
- `make release-check VERSION=x.y.z`
- `make release VERSION=x.y.z` (dry-run by default; guarded publication requires
  `PUBLISH=1 EXPECTED_SHA=<approved-main-sha>` after merge and green `main` CI)

Prepare `VERSION`, `VERSION.yml`, `README.md`, and `CHANGELOG.md` through a
reviewed PR; never create a top-level `releases/` directory in the engine, push
directly to `main`, or rewrite an existing tag or release.
