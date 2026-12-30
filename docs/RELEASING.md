# Versioning and release workflow

BookWorks engine versions (`vX.Y.Z`) are independent of collection and
publication versions. Routine maintenance commits accumulate under
`## Unreleased` in the root [CHANGELOG.md](../CHANGELOG.md); version metadata
is bumped only in a dedicated, reviewed release preparation PR.

## Release invariants

- **Never create a top-level `releases/` directory** in the engine repository;
  public CI explicitly forbids `releases/` and other collection directories.
- **Never push directly to `main`, force-push, or rewrite published tags.**
- **Separate preparation from publication:** preparation updates tracked
  metadata for PR review; tag creation and GitHub release publication occur
  only after the preparation PR merges to `main` and `main` push CI passes.
- **Deterministic release notes:** Markdown release notes are rendered directly
  from the reviewed version section of `CHANGELOG.md` (no TODO placeholders,
  private details, or raw commit-log dumps) and used verbatim for the GitHub
  release.
- **Collection release tooling stays separate:** `collection.mk`'s
  `release-editions` (`shared/scripts/release_editions.py`) manages publication
  editions inside collections and is unaffected by standalone engine releases.

## Standardized Make targets

| Target | Purpose | Mutates Git/Remote? |
|---|---|---|
| `make prepare-release VERSION=x.y.z [RELEASE_DATE=YYYY-MM-DD] [DRY_RUN=1]` | Update `VERSION`, `VERSION.yml`, `README.md`, and `CHANGELOG.md` (moving `## Unreleased` entries into `## x.y.z - YYYY-MM-DD` while keeping `## Unreleased` and earlier history) and run engine checks. | Local files only (none when `DRY_RUN=1`); never commits, tags, or pushes. |
| `make release-notes [VERSION=x.y.z] [OUTPUT=/path/to/notes.md]` | Render deterministic Markdown release notes from `CHANGELOG.md` to stdout or an explicit local path outside `releases/`. | Read-only (or writes chosen local file). |
| `make release-check [VERSION=x.y.z] [SKIP_CHECKS=1]` | Validate consistent `VERSION`, `VERSION.yml`, `README.md`, `CHANGELOG.md`, release date, deterministic notes, tag progression, forbidden-directory absence, and `make test` + `make examples`. | Read-only. |
| `make release VERSION=x.y.z [PUBLISH=1 EXPECTED_SHA=<40-hex>]` | **Dry-run plan by default.** With explicit `PUBLISH=1 EXPECTED_SHA=<sha>`, verifies public repo, clean checkout, exact `main` commit, green `push` CI on `main`, and immutable tags before creating annotated `vX.Y.Z` tag and GitHub release. | None in dry run; tag + GitHub release only with `PUBLISH=1 EXPECTED_SHA=...`. |
| `make release-bookworks VERSION=x.y.z` | Compatibility alias for `make prepare-release`. | Same as `prepare-release`. |

## Initial release versus incremental release

- **Initial release (no `v*` tags exist yet):** `prepare-release` and
  `release-check` classify the release as `initial` and allow validating
  existing initial version metadata (for example `1.0.0`) without requiring a
  version bump when no `v1.0.0` tag exists yet.
- **Incremental release (one or more `v*` tags exist):** `prepare-release`
  classifies the release as `incremental`, requires `VERSION` to be strictly
  greater than the highest published `v*` SemVer tag, rejects any existing
  immutable tag, and requires a `release_date` in `VERSION.yml` and
  `CHANGELOG.md`.

## Exact operator workflow (macOS / Linux)

### Phase 1: Prepare and review the release PR

Ensure `CHANGELOG.md` has reviewed entries under `## Unreleased` (no `TODO` or
`TBD` placeholders), then run from a clean checkout of `main`:

```bash
git switch main
git pull --ff-only origin main

# 1. Dry-run preparation first (no files modified):
make prepare-release VERSION=1.0.1 RELEASE_DATE=2026-12-30 DRY_RUN=1

# 2. Apply metadata and changelog updates on a topic branch:
git switch -c release/v1.0.1
make prepare-release VERSION=1.0.1 RELEASE_DATE=2026-12-30

# 3. Inspect deterministic release notes and validate everything:
make release-notes VERSION=1.0.1
make release-check VERSION=1.0.1

# 4. Commit and open a reviewed pull request (never push directly to main):
git diff -- VERSION VERSION.yml README.md CHANGELOG.md
git add VERSION VERSION.yml README.md CHANGELOG.md
git commit -m "chore: prepare v1.0.1 release"
git push -u origin release/v1.0.1
gh pr create --base main --head release/v1.0.1 --title "Prepare BookWorks v1.0.1 release"
```

Review the pull request, wait for all required checks to pass, and merge via
normal repository review.

### Phase 2: Verify `main` CI and publish (operator opt-in)

After the release PR is merged to `main` and the `push` CI workflow on `main`
completes with `success`:

```bash
git switch main
git pull --ff-only origin main
EXPECTED_SHA="$(git rev-parse HEAD)"

# 1. Run the default dry-run plan first (zero mutations):
make release VERSION=1.0.1 EXPECTED_SHA="$EXPECTED_SHA"

# 2. Execute guarded tag + GitHub release publication:
make release VERSION=1.0.1 PUBLISH=1 EXPECTED_SHA="$EXPECTED_SHA"
```

Before creating any tag or GitHub release, `PUBLISH=1` enforces all of the
following checks and fails closed on any discrepancy:

1. Standalone engine repository with no forbidden top-level collection
   directories (`releases/`, `publications/`, etc.).
2. Clean Git working tree.
3. `origin` remote matches `RayzorDuff/BookWorks` and GitHub API confirms
   `private == false`.
4. Local `HEAD` and remote `main` both equal `EXPECTED_SHA`.
5. A completed GitHub Actions `push` run of workflow `CI` on `main` for
   `EXPECTED_SHA` succeeded (`conclusion == "success"`).
6. Consistent `VERSION`, `VERSION.yml`, `README.md`, `CHANGELOG.md`, and
   placeholder-free deterministic Markdown release notes.
7. Tag immutability: if `vX.Y.Z` exists locally or remotely on a different
   commit (or as a lightweight tag), publication aborts without modifying it.

### Safe partial-completion retry

If tag creation/push succeeded but GitHub release creation was interrupted,
re-running the exact same `make release VERSION=x.y.z PUBLISH=1 EXPECTED_SHA=...`
command verifies that the existing annotated tag resolves to `EXPECTED_SHA`,
skips tag mutation, and creates only the missing GitHub release. If both the
tag and GitHub release already exist for `EXPECTED_SHA`, the command reports
the existing release and exits cleanly without overwriting anything.
