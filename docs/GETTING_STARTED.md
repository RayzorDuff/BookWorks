# Getting started and installation

## Prerequisites

### Required for offline tests and validation

- **Python 3.11+** with `venv` and `pip`
- **Git** and **GNU Make**

### Required for document rendering and synthetic example builds

- **Pandoc** (`pandoc` on `PATH`) — converts assembled Markdown to HTML, DOCX,
  and LaTeX. Pandoc is invoked as an external executable and is not bundled.
- **LibreOffice Writer** (`soffice` / `libreoffice`) — default PDF conversion
  backend for styled DOCX and standard example builds.
- **librsvg** (`rsvg-convert`) — optional SVG-to-PNG rasterization for figures
  and covers.
- **XeLaTeX or LuaLaTeX** — required for print-production PDFs (`composite`,
  `manuscript-check`, and `BOOKWORKS_PDF_BACKEND=latex`). LibreOffice PDFs do
  not pass print-production preflight checks.

## Engine setup

Clone the repository and create the local Python virtual environment:

```bash
make setup
```

`make setup` creates `.venv/` and installs Python dependencies from
`requirements.txt` (`pypdf`, `pypdfium2`, `reportlab`, `Pillow`, `PyYAML`,
`jsonschema`, and related libraries). PyMuPDF is intentionally excluded from
the public engine environment.

## Running verification commands

```bash
make test        # Offline unit and regression test suite (no network or credentials)
make examples    # Run print example and validate + build all synthetic collections
git diff --check # Check whitespace and conflict markers
```

Notes on local environments:

- `make test` runs offline without credentials. Three tests in the suite skip
  automatically if `pandoc` is not installed locally; all remaining unit tests
  still execute.
- `make examples` runs `examples/print-collection/run.py` (which uses Python
  libraries only) and then executes `validate` and `build` across every
  synthetic collection under `examples/*/bookworks.yml`, which requires
  `pandoc` and LibreOffice for HTML/DOCX/PDF output.
- Public GitHub Actions CI (`.github/workflows/ci.yml`) installs Python 3.11,
  Pandoc, LibreOffice Writer, `librsvg2-bin`, and `fonts-dejavu-core` and runs
  `make setup test examples` on every pull request and push to `main`.

## Running against a collection from the engine directory

```bash
make validate-collection COLLECTION=examples/minimal-collection
make build-collection COLLECTION=examples/minimal-collection
```

To use the full set of collection targets (`list`, `doctor`, `build-book`,
`validate-assets`, `audit-assets`, and more), run `make` inside the collection
directory using a two-line collection `Makefile` as described in
[Engine and collection contract](COLLECTIONS.md).

## Optional bounded live smoke checks

```bash
make smoke
```

`make smoke` is never run by offline tests or CI. It executes two small,
time- and byte-bounded public requests (`fema-nfhl` layer description and
`usgs-3dep` elevation point for a public landmark) and retains no files.
