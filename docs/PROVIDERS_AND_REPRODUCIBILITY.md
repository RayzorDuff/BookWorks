# Acquisition providers and reproducible reconstruction

BookWorks acquires public geospatial, property, imagery, and archival records
through a uniform provider interface and queue schema, keeping raw payloads
outside Git and recording structured provenance.

## Provider contract

All acquisition adapters inherit from `AcquisitionProvider` in
`shared/providers/base.py` and are registered in `shared/providers/registry.py`:

- Declare `name`, `version`, and `supported_operations`.
- Accept `AcquisitionRequest(job_id, provider, operation, parameters, archive_root, dry_run, aoi)`.
- Return `AcquisitionResult(status, message, artifacts, metadata, ...)`.
- Raise `ProviderSchemaError` (subclass of `ProviderError`, non-retryable)
  when an upstream page or API response no longer matches the expected layout;
  never report an unreadable upstream response as zero results.
- Honor `dry_run=True` with zero network calls.

Queue jobs live under `<collection>/research/acquisition-queue/jobs/*.yml` and
conform to `shared/schemas/acquisition-job.schema.json`.
`shared/scripts/acquisition_queue.py` validates, runs, and audits jobs, storing
external payloads under `asset_roots.property-public-data` in
`.bookworks.local.yml`.

## Adding a provider or jurisdiction

1. Add the adapter module under `shared/providers/`.
2. Register it in `shared/providers/registry.py`.
3. Add synthetic dry-run example jobs in
   `examples/property-atlas/research/acquisition-queue/jobs/` for every
   supported operation.
4. Add offline synthetic parser and failure-handling tests in `shared/tests/`.
5. Add the provider and its operations to `examples/coverage.yml`, including
   live-service limitations. `make test` fails if any registered provider
   operation is missing from `examples/coverage.yml`.

Live checks belong exclusively in `examples/smoke.py` (`make smoke`), with
strict timeouts, byte ceilings, and explicit public targets. Deterministic
tests never access the network.

## Reproducible provider data and imagery (restricted pilot)

**Status:** Explicitly restricted **dry-run and offline-fixture pilot**
implemented in `shared/scripts/reconstruct_provider_data.py` with JSON
Schema `shared/schemas/reproducibility-receipt.schema.json` and offline
synthetic data + imagery tests in
`shared/tests/test_provider_reconstruction.py`.

**Live upstream reconstruction is intentionally disabled.** The reviewed
adapters can run through the bounded transport below, but only against an
offline server on the same machine. There is no live mode, flag, or approval
that changes this; enabling one needs its own review.

### Enforced network limits (`BoundedTransport`)

**Status:** implemented and tested offline, including over TLS. Used by bounded
reconstruction and by `make smoke`.

`shared/providers/bounded_http.py` replaces `urlopen` for providers that accept
an `opener`. One transport holds one budget for one provider call:

| Limit | Enforcement |
|---|---|
| Bytes | Every byte received is counted, including headers, redirects, and error bodies. An announced length over the limit is refused before the body is read. |
| Total time | Checked while connecting, reading, and waiting, so a slow trickle cannot outlast it |
| Silence | Longest wait for the next byte; a provider's own longer timeout is shortened |
| Requests and redirects | Counted together with retries; redirects have their own ceiling too |
| Spacing | Minimum interval between request starts, including after failures |
| Hosts | Exact host names over HTTPS, checked again on every redirect and against private addresses |
| Cancellation | A `threading.Event`, noticed within a fraction of a second |

After any limit is hit the transport stays closed, so a provider's retry loop
cannot spend more. Requests carrying credentials are refused. `usage()` reports
counts, host names, and limits for a receipt, never URLs or headers.

`shared/providers/bounded.py` lists the providers that can use it:
`fema-nfhl`, `noaa-swdi`, `usda-cdl`, `usda-naip`, `usda-ssurgo`, `usfws-nwi`,
`usgs-3dep`, and `usgs-3dhp`. All are U.S. federal public-domain sources. Every
other provider is refused. Most county adapters accept an opener but have not
been reviewed for this; `govos-publicsearch` drives a browser and
`nebraska-assessors-online` builds its own session, so neither can use it as
written; `gmail` and `manual` hold original evidence and are never replayed.

Limits of the transport itself: proxy settings are ignored, a name lookup that
hangs is abandoned rather than stopped, a TLS handshake delays cancellation by
up to the silence limit, and decompression performed by a provider is not
counted.

### Approved bounded runs

**Status:** implemented, offline fixtures only.

`reconstruct_stage(..., execute=True, fixture_transport=..., approval=...)` runs
the real adapters through the transport. It refuses a transport that could reach
another machine, or that does not carry exactly this run's limits.

1. **Request.** `--write-approval-request FILE` writes every planned call: its
   provider and version, operation, parameters, area, hosts, expected outputs,
   and the limits for the whole run. Providers that cannot be bounded are left out.
2. **Approve.** A person fills in `approved_by`, `approved_at`, and `expires_at`
   (at most seven days later, with time zones).
   `--check-approval FILE` checks the result without running anything.
3. **Run.** Any difference from the approved request refuses the run before the
   first connection. An approval is used once per staging root, under
   `approvals/`. Reusing verified outputs does not use one.
4. **Stage.** One request, byte, and time budget covers the whole run. Before
   promotion, a limit or cancellation discards the output even if the adapter
   hid it, and only reported plain files are accepted. Promoted files are read
   back and compared with the receipt; if that fails, they are removed.

The approval file records a decision; it does not prove who made it. Anyone who
can edit the file can fill it in.

Still required before live reconstruction can be considered (#7):

1. A separate decision on whether and how to add a live mode, including who may
   approve and where approvals are kept. Today's approvals name
   `bounded_fixture` and would not be valid for it.
2. Separately approved live smoke tests of the eight providers.
3. Operator acceptance.

### Library of Congress newspaper page (fixtures only)

**Status:** parser and adapter tested with invented responses. Not registered,
and unable to contact the Library of Congress.

`shared/providers/loc_newspaper_page.py` takes an LCCN, issue date, edition, and
page. It does not search. It stores:

| File | Contents |
|---|---|
| `issue-<hash>.json` | The issue record, exactly as received |
| `page-N-<hash>.<jp2, tif or jpg>` | The page image, the best format listed |
| `page-N-ocr-<hash>.xml` | The archive's OCR as ALTO, uncorrected |
| `page-N-record-<hash>.json` | Identifiers, rights as stated, source addresses, hashes, and the OCR software if the file names it. `interpretation` is always empty. |

- **Nothing is written** unless every response passes. It refuses a different
  newspaper, date, or edition; other hosts; web pages such as a CAPTCHA; files
  that are not what they claim; and restricted access.
- **Rights** are copied, never judged. If the record states none, a person must
  review it and set `allow_unstated_rights`.
- **Repeats** create no new image, OCR, or page record. Changed content is stored
  beside the old, and the result says what changed. A page with no OCR is
  reported as `partial`.
- **Speed:** at least six seconds between requests, from the Library's request
  for [no more than 10 a minute](https://www.loc.gov/legal/).

The Library documents the issue address, the text service, and the fields of an
item, but not what a page entry contains. It also advises against relying on
item fields. The module lists each assumption.

Before any live use: one separately approved request to confirm those
assumptions, a fresh check of the terms, and registration with an example job.

### Source record classification

Rather than treating every cached file as an irreplaceable original, BookWorks
classifies records into four explicit categories:

| Class | Meaning | Reconstruction behavior |
|---|---|---|
| `original` | Primary evidence (email `.eml`, correspondence, deeds, receipts, manual worksheets, `gmail` / `manual` providers) | Retained unchanged; never reconstructed or overwritten |
| `provider_reproducible` | Public datasets, spatial layers, elevation/soils/hydrology, and public imagery provenance replayable via a registered provider + operation + parameters | Eligible for bounded staged reconstruction into a clean staging workspace |
| `generated` | Derived BookWorks outputs (rendered maps, publication builds, covers) | Rebuilt by engine generators, not upstream providers |
| `unresolved` | Incomplete provenance, unknown/retired provider, or ambiguous origin | Reported explicitly for manual review |

### Reproducibility receipts

Each target produces a schema-validated receipt conforming to
`shared/schemas/reproducibility-receipt.schema.json` containing:

- `classification` and `reproducibility_status` (`verified_exact`,
  `changed_requires_review`, `unverified_staged`, `partial`,
  `skipped_non_reproducible`, `dry_run_planned`, `failed`, `unresolved`)
- `provider`, `provider_version`, `operation`, and exact validated `parameters`
- `provenance` (`job_id`, `source_document_id`, `source_uri`, per-output
  `baseline_outputs`, notes)
- `retrieval` (`retrieved_at`, `mode` in `dry_run` / `synthetic_fixture` /
  `bounded_fixture`, `elapsed_seconds`, `idempotent_reuse`, active `limits`).
  Bounded runs also require `approval_sha256` and `network`: requests, redirects,
  bytes, hosts, limits, and what stopped the call. `network` is null when no call
  was made. URLs, headers, and the approver's name are not copied here.
- `staging_verification` (files read back after promotion), required for bounded
  runs that produced output
- `rights_and_attribution` (`license`, `attribution`, `redistribution_allowed`, notes)
- `outputs` (per-output relative path, SHA-256, `size_bytes`, `media_type`,
  `comparison_status` distinguishing `exact_match`, `content_changed`,
  `unverified_new`, and `missing_expected`, plus diff summary). Adapters put part
  of the content hash in file names, so a changed output is matched to its
  baseline by the rest of the name, and `expected_path` records which one.
- `limitations`

### Running a non-destructive dry run

```bash
.venv/bin/python shared/scripts/reconstruct_provider_data.py \
  --jobs-dir examples/property-atlas/research/acquisition-queue/jobs \
  --staging-root /tmp/bookworks-reconstruct-stage \
  --max-items 200 \
  --json
```

Safety guards enforced by `reconstruct_provider_data.py`:

- **Restricted to dry-run / offline fixtures:** `--execute` via CLI is always
  rejected, with or without an approval.
- **Trusted test-only fixture interface:** programmatic execution via
  `reconstruct_stage(..., execute=True, synthetic_mode=True, providers={...})`
  is a trusted test-only interface that **requires** an explicitly injected,
  non-empty mapping of offline `AcquisitionProvider` test doubles. Passing
  `providers=None`, an empty mapping, or any production provider class from
  `shared.providers.*` fails closed before provider selection or any staging
  mutation; the synthetic execution path never selects `provider_registry()`.
  Injected fixtures run in-process and must be trusted test code.
- **Non-replayable exclusions cannot be overridden:** original providers
  (`gmail`, `manual`), original document types, restricted privacy
  sensitivities, unapproved operations, and credential/traversal parameters are
  never replayed even if an explicit `reproducibility_class` is set.
- **Complete workspace and report protection:** automatically protects all
  configured `asset_roots`, `artifact_root` / `artifact_roots`,
  `artifact_fallback_roots`, collection directories, and input job directories
  (including via symlink). `--report` requires a nonexistent path outside all
  protected roots and writes exclusively (`O_EXCL`), never overwriting existing
  files even in dry-run.
- **Isolated temporary staging & cleanup (synthetic fixtures):** stages each
  call into a temporary directory under `--staging-root`, enforces post-call
  time and directory-byte checks before promotion, cleans up temp files on any
  failure, and applies rate-limit spacing after every attempted call (including
  failed calls).
- **Strict idempotency & no overwrite on invalid receipts:** reuses existing
  staged outputs only when a schema-valid receipt matches provider, provider
  version, operation, parameters, baseline outputs, and on-disk hashes; refuses
  to overwrite existing staging files when a receipt is missing, invalid, or
  mismatched.
- **Honest baseline comparison:** `verified_exact` requires declared per-output
  baseline digests matching every produced output; missing baselines yield
  `unverified_staged`, missing expected outputs yield `partial`, and readable
  outputs with changed bytes yield `content_changed` / `changed_requires_review`
  (requiring human review rather than claiming independent upstream verification).

### Known limitations (what cannot be reconstructed reliably)

- Live upstream reconstruction is disabled. Eight providers can run within
  enforced network limits, tested against an offline server only.
- Private correspondence, scanned originals, authenticated sources, and
  human-reviewed worksheets.
- Portals requiring interactive login, session cookies, CAPTCHAs, or private
  API keys.
- Copyrighted or commercially licensed imagery without explicit redistribution
  rights.
- Upstream services that retire endpoints or mutate historical snapshots
  without immutable versioning (readable byte changes require human review).
