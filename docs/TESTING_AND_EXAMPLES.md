# Testing and synthetic examples

All engine tests and examples use invented data, run completely offline, and
require no credentials or private repositories.

## Verification commands

From the engine root:

```bash
make setup       # Create .venv and install requirements.txt
make test        # Run all offline unit and regression tests in shared/tests/
make examples    # Run print example and validate + build synthetic collections
git diff --check # Verify clean whitespace and absence of conflict markers
```

## Synthetic collections under `examples/`

| Collection | Demonstrated capabilities |
|---|---|
| `examples/minimal-collection` | Collection discovery, manifest validation, minimal HTML build, engine pinning |
| `examples/property-atlas` | Build profiles, HTML/DOCX/PDF outputs, catalogs, custom renderer extension (`well_summary.py`), areas of interest, parcel-map configuration, dry-run acquisition jobs for every registered provider operation |
| `examples/evidence` | External email and attachment source workspaces, provenance records, generated source index |
| `examples/print-collection` | Composite volume assembly, paperback cover generation, and print preflight (`run.py`) |

See [examples/README.md](../examples/README.md) for quick-start commands.

## Coverage enforcement (`examples/coverage.yml`)

`examples/coverage.yml` maps every engine feature and every registered provider
operation to its synthetic example and regression tests, and explicitly lists
unexercised limitations. `shared/tests/test_examples.py` fails `make test` if:

- Any feature row references a nonexistent example or test file.
- Any registered provider or operation lacks a coverage row or valid dry-run
  example job.
- Any dry-run example job fails schema validation or attempts network access.

## Running focused regression tests

Run specific test modules from the engine root:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest -v \
  shared/tests/test_attachment_portability.py \
  shared/tests/test_release_bookworks.py \
  shared/tests/test_provider_reconstruction.py \
  shared/tests/test_render_paths.py \
  shared/tests/test_documentation.py
```

## Optional bounded network smoke tests

```bash
make smoke
```

`examples/smoke.py` executes two bounded public requests (`fema-nfhl`
`describe_layer` and `usgs-3dep` `query_point` at a public landmark) with
time (90 s), byte (5 MiB), request, and host limits enforced during the
transfer, retaining nothing. It is never
executed by `make test`, `make examples`, or public CI.

## Public GitHub Actions CI

`.github/workflows/ci.yml` runs on every pull request and push to `main` with
read-only `contents: read` permissions and enforces:

1. Single expected root commit (`vars.ENGINE_ROOT_COMMIT`) to block accidental
   pushes of unrelated legacy history.
2. Absence of top-level collection directories (`publications`, `catalogs`,
   `research`, `archive`, `migration`, `releases`, `composites`).
3. Full `make setup test examples` on `ubuntu-latest` with Python 3.11,
   Pandoc, LibreOffice Writer, `librsvg2-bin`, and DejaVu fonts.
