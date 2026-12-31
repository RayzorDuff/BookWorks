# Source workspaces, provenance, and content-addressed attachments

BookWorks keeps primary source evidence, bulky datasets, and generated binary
outputs **outside Git**. Collections track only structured metadata, provenance
records, and cryptographic checksums.

## External source workspaces

Machine-local paths are declared in `<collection>/.bookworks.local.yml`:

```yaml
asset_roots:
  example-sources: /absolute/path/to/sources
artifact_roots:
  example-collection: /absolute/path/to/artifacts
```

Rules enforced by `shared/scripts/asset_workspaces.py`:

- Workspace names must match `^[a-z0-9]+(?:-[a-z0-9]+)*$`.
- Duplicate YAML keys and relative root paths are rejected.
- `bwasset://<workspace>/<relative-path>` rejects `..`, `.`, backslashes,
  Windows drive prefixes, query strings, and fragments.
- Every resolved path (after expanding symlinks) must stay inside its
  configured workspace root.
- **No cross-workspace fallback:** an asset in workspace B can never satisfy a
  URI naming workspace A.

## Source-document provenance

Canonical source records live in `<collection>/catalogs/source-documents/*.yml`
(validated against `shared/schemas/source-document.schema.json`). Each record
captures `asset.uri`, `original_filename`, `media_type`, `size_bytes`,
`sha256`, privacy classification, intake provenance, and extraction status.

`make check-source-assets` (`check_source_assets.py`) guards protected Git
directories (`archive/correspondence/`, `archive/legal/`,
`archive/personal-writings/`, and bulky `archive/acquisitions/**/datasets/`
files > 25 MiB) against accidental commits of original binary evidence.

## Content-addressed attachment portability

Existing source archives (especially those synchronized across Linux, macOS,
and cloud-backed drives) can store content-addressed attachments as:

- Extensionless SHA-256 filenames (`<sha256>`)
- Explicit opaque blobs (`<sha256>.blob`)
- MIME-based extension filenames (`<sha256>.pdf`, `<sha256>.png`, etc.)
- Canonically equivalent Unicode filenames or parent directories (NFC vs. NFD)

BookWorks handles these variants safely in `resolve_verified_asset()`
(`shared/scripts/asset_workspaces.py`):

1. **SHA-256 is authoritative:** content-addressed filenames and declared
   `sha256` fields are verified against the actual file bytes before accepting
   any match.
2. **Non-destructive resolution order (within the named workspace only, using actual stored directory-entry spellings):**
   - Exact stored spelling at every directory and filename segment -> `exact`
     (exact matches always take priority over canonical equivalents; if a
     filesystem such as HFS+ normalizes the stored directory entry itself to
     match the requested spelling, `exact` reflects the actual stored name).
   - Unique canonical Unicode equivalent (NFC/NFD) at any directory or leaf
     segment when the stored directory entry differs from the requested
     spelling -> `unicode_equivalent` (consistent on both Linux ext4 and
     normalization-insensitive filesystems such as macOS APFS, without
     reporting the matched file as a false self-alias sibling).
   - Unique content-addressed SHA-256 extension variant in the resolved parent
     directory -> `extension_variant`.
3. **Fail-closed rejections:**
   - `hash_mismatch` / `size_mismatch`: bytes do not match authoritative SHA-256
     or declared size.
   - `ambiguous_match`: multiple extension variants or multiple canonically
     equivalent Unicode files exist for the requested reference.
   - `unsafe_path`: traversal or symlink target escapes the configured workspace.
   - `missing` / `workspace_unconfigured`: asset absent in the named workspace
     (never falls back to another workspace).
4. **MIME-based conventions for new attachments:** newly extracted Gmail
   attachment blobs (`shared/providers/gmail_archive.py`) use deterministic
   MIME-based extensions (`content_addressed_filename()`, falling back to
   `.blob` when unknown) while continuing to read and reuse legacy
   extensionless and `.blob` archives without renaming manifests or files.

## Read-only integrity audit

Run a non-destructive audit across source-document catalogs and optional
attachment manifests:

```bash
# Inside a collection:
make validate-assets   # Strict validation (fails on unconfigured workspaces or errors)
make audit-assets      # Read-only audit with match-kind and sibling notices

# Directly with optional attachment manifests and JSON output:
.venv/bin/python shared/scripts/validate_assets.py \
  --audit --json \
  --catalog-root catalogs/source-documents \
  --attachment-manifest /path/to/manifests/attachments.yml
```

The audit never modifies archives or manifests and reports per-entry `status`,
`match_kind` (`exact`, `unicode_equivalent`, `extension_variant`), error
`reason`, conflicting candidate lists, and sibling-variant notices.

## Publication asset archive lifecycle

For untracked publication imagery (generated maps, covers, materialized art),
`shared/scripts/publication_assets.py` provides four collection targets:

- `make assets-inventory [BOOK=...]` — list required assets and status (`tracked`, `present`, `archived`, `missing`).
- `make assets-archive [BOOK=...]` — copy locally available untracked assets into the collection artifact root without overwriting differing archived copies.
- `make assets-materialize [BOOK=...] [FROM=/readonly/path]` — restore missing assets with checksum and boundary verification.
- `make assets-verify [BOOK=...]` — fail when any required publication asset is missing.
