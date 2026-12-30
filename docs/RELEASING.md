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
| `make release VERSION=x.y.z [PUBLISH=1 EXPECTED_SHA=<40-hex>] [CANONICAL_TAG_PUSH=1]` | **Dry-run readiness plan by default** (explicitly lists all unmet conditions). With explicit `PUBLISH=1 EXPECTED_SHA=<sha>`, verifies exact public repo + stable numeric repository ID, effective tag push destination (rejecting host/path mismatches, URL rewrites, and multiple push destinations), clean checkout, exact `main` commit, green `push` CI workflow + `engine` job, and immutable annotated peeled tags before creating `vX.Y.Z` and the GitHub release. | None in dry run; tag + GitHub release only with `PUBLISH=1 EXPECTED_SHA=...`. |
| `make release-bookworks VERSION=x.y.z` | Compatibility alias for `make prepare-release`. | Same as `prepare-release`. |

## Initial release versus incremental release

- **Initial release (no `v*` tags exist yet):** `prepare-release` and
  `release-check` classify the release as `initial` and allow validating
  existing initial version metadata (for example `1.0.0`) without requiring a
  version bump when no `v1.0.0` tag exists yet.
- **Incremental release (one or more `v*` tags exist):** `prepare-release`
  classifies the release as `incremental`, requires `VERSION` to be strictly
  greater than the highest published `v*` SemVer tag, verifies prior `v*` tags
  are annotated and ancestors of `HEAD`, rejects any existing immutable tag,
  and requires matching `release_date` values in **both** `VERSION.yml` and the
  `CHANGELOG.md` heading plus `framework.status: released`.

## Exact operator workflow (macOS / Linux)

### Phase 1: Prepare and review the release PR

Ensure `CHANGELOG.md` has reviewed entries under `## Unreleased` (no `TODO` or
`TBD` placeholders), then run from a clean checkout of `main`:

```bash
git switch main
git pull --ff-only origin main

# 1. Dry-run preparation first (no files modified):
make prepare-release VERSION=1.1.0 RELEASE_DATE=2026-12-30 DRY_RUN=1

# 2. Apply metadata and changelog updates on a topic branch:
git switch -c release/v1.1.0
make prepare-release VERSION=1.1.0 RELEASE_DATE=2026-12-30

# 3. Inspect deterministic release notes and validate everything:
make release-notes VERSION=1.1.0
make release-check VERSION=1.1.0

# 4. Commit and open a reviewed pull request (never push directly to main):
git diff -- VERSION VERSION.yml README.md CHANGELOG.md
git add VERSION VERSION.yml README.md CHANGELOG.md
git commit -m "chore: prepare v1.1.0 release"
git push -u origin release/v1.1.0
gh pr create --base main --head release/v1.1.0 --title "Prepare BookWorks v1.1.0 release"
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

# 1. Run the default dry-run readiness plan first (zero mutations):
make release VERSION=1.1.0 EXPECTED_SHA="$EXPECTED_SHA"

# 2. Execute guarded tag + GitHub release publication:
make release VERSION=1.1.0 PUBLISH=1 EXPECTED_SHA="$EXPECTED_SHA"

# If your checkout intentionally disables origin pushurl (for example `no_push`),
# pass CANONICAL_TAG_PUSH=1 to push only refs/tags/v1.1.0 to the canonical
# GitHub HTTPS URL without modifying .git/config:
make release VERSION=1.1.0 PUBLISH=1 EXPECTED_SHA="$EXPECTED_SHA" CANONICAL_TAG_PUSH=1
```

Before creating any tag or GitHub release, `PUBLISH=1` enforces all of the
following checks and fails closed on any discrepancy (never printing
credential-bearing remote URLs):

1. Standalone engine repository with no forbidden top-level collection
   directories (`releases/`, `publications/`, etc.).
2. Clean Git working tree.
3. Exact `github.com` host and `owner/repo` match on both fetch URL and
   effective push destination (rejecting unexpected hosts/paths, multiple push
   URLs, and `url.*.insteadOf` / `pushInsteadOf` rewrites to another target),
   plus GitHub API verification of `full_name`, stable repository ID, and
   `private == false`.
4. Local `HEAD` and remote `main` both equal `EXPECTED_SHA`, re-checked
   immediately before tag mutation and before GitHub release creation.
5. A completed GitHub Actions `push` run of workflow `CI` **and** its required
   `engine` job on `main` for `EXPECTED_SHA` succeeded (`conclusion == "success"`).
6. Consistent `VERSION`, `VERSION.yml` (`status: released` and `release_date`),
   `README.md`, dated `CHANGELOG.md` heading, prior tag ancestry, and
   placeholder-free deterministic Markdown release notes.
7. Tag immutability: remote tags must be true annotated peeled tags (`^{}`)
   resolving to `EXPECTED_SHA`; lightweight tags or differing tag objects abort
   immediately. Non-404 GitHub release lookup errors also fail closed.

### Safe partial-completion retry

If an annotated tag already exists remotely and peels to `EXPECTED_SHA` while
the GitHub release was not yet created, re-running
`make release VERSION=x.y.z PUBLISH=1 EXPECTED_SHA=...` verifies the remote
annotated tag without fabricating a different local tag object or pushing, and
creates only the missing GitHub release. If both the matching annotated tag and
GitHub release already exist, the command reports the existing release and exits
cleanly without overwriting anything.
