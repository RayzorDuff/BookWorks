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

## Reproducible provider data and imagery (staged pilot)

**Status:** Pilot implemented in `shared/scripts/reconstruct_provider_data.py`
with JSON Schema `shared/schemas/reproducibility-receipt.schema.json` and
offline synthetic data + imagery tests in
`shared/tests/test_provider_reconstruction.py`.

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

Each target produces a structured receipt conforming to
`shared/schemas/reproducibility-receipt.schema.json` containing:

- `classification` and `reproducibility_status` (`verified_exact`,
  `upstream_changed`, `skipped_non_reproducible`, `dry_run_planned`, `failed`,
  `unresolved`)
- `provider`, `provider_version`, `operation`, and exact `parameters`
- `provenance` (`job_id`, `source_document_id`, `source_uri`, `original_sha256`, notes)
- `retrieval` (`retrieved_at`, `mode`, `elapsed_seconds`, `idempotent_reuse`, active `limits`)
- `rights_and_attribution` (`license`, `attribution`, `redistribution_allowed`, notes)
- `outputs` (relative path, SHA-256, `size_bytes`, `media_type`,
  `comparison_status` distinguishing `exact_match` from `upstream_changed`,
  and structural diff summary)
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

- **Dry-run by default:** `--execute` is required to invoke providers; live
  network reconstruction additionally requires explicit operator approval
  (`--execute --approve-live`).
- **Non-overwrite containment:** refuses any `--staging-root` that overlaps an
  existing source archive or collection `archive/`/`sources/` directory, and
  rejects provider artifacts that escape the staging directory.
- **Bounded execution:** enforces `--max-items`, `--max-bytes`,
  `--max-seconds`, and `--min-interval-seconds` rate limiting.
- **Idempotency:** re-running against the same `--staging-root` verifies
  existing staged receipts and output SHA-256 digests and reuses them without
  re-fetching.
- **Exact vs. upstream change:** valid parseable outputs (JSON, PNG, TIFF)
  whose SHA-256 changed upstream are recorded as `upstream_changed` rather than
  silently passing as `exact_match` or falsely crashing; broken schemas and
  corrupt signatures fail closed as `failed`.

### Known limitations (what cannot be reconstructed reliably)

- Private correspondence, scanned originals, and human-reviewed worksheets.
- Portals requiring interactive login, session cookies, CAPTCHAs, or private
  API keys.
- Copyrighted or commercially licensed imagery without explicit redistribution
  rights.
- Upstream services that retire endpoints or mutate historical snapshots
  without immutable versioning (flagged as `upstream_changed` or `failed`).
