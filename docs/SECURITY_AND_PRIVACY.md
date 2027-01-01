# Security and privacy boundaries

## Public repository boundary

Everything committed, pushed, commented, or attached in `RayzorDuff/BookWorks`
is public. Never place any of the following in this repository:

- Private publications, manuscripts, correspondence, legal filings, or
  personal records.
- Real personal names, street addresses, parcel identifiers, email headers,
  account numbers, or private repository references.
- Credentials, OAuth tokens, private keys, or production endpoint URLs.
- Generated private artifacts or private archive inventories.

Use entirely synthetic fixtures for tests and examples. Explicitly
redistributable public material must carry documented rights and attribution.

## Repository ancestry and isolation guards

- **Single root commit guard:** `.github/workflows/ci.yml` verifies that
  `git rev-list --max-parents=0 HEAD` equals the repository variable
  `ENGINE_ROOT_COMMIT` so a stale or misconfigured clone cannot accidentally
  push unrelated private history into the public engine.
- **Forbidden collection directories:** CI and release checks fail if any
  top-level collection directory (`publications`, `catalogs`, `research`,
  `archive`, `migration`, `releases`, `composites`) exists in the engine.
- **Minimal CI permissions:** `.github/workflows/ci.yml` uses `contents: read`
  only, with no secrets, no private builds, and no artifact uploads.

## Path containment and data integrity

- `bwasset://` URIs reject `..`, `.`, backslashes, Windows drive prefixes,
  query strings, fragments, and symlinks resolving outside their configured
  workspace root (`shared/scripts/asset_workspaces.py`).
- Cross-workspace fallback is prohibited: an unconfigured or missing asset in
  workspace A never resolves against workspace B.
- Content-addressed attachments are verified by SHA-256; hash mismatches and
  ambiguous candidates fail closed.
- Collection builds reject chapters, appendices, catalogs, Canva manifests,
  manifest adapters, `build/`, and `output/` paths that escape the collection
  (or publication) root, including via symlink.
- Files referenced by a manuscript or named in `book.yml` (figures, tables,
  covers, bibliographies, logos, chapter artwork, and files those SVGs and
  stylesheets name in turn) must resolve inside the collection or, for
  manuscript references, a configured source workspace. The check
  (`shared/scripts/render_paths.py`) runs on Pandoc's parse of the merged
  manuscript, so it applies equally to every output format and to content added
  by generated includes and adapters. SVG entity declarations are refused.
- Publication asset archiving and materialization reject symlinks escaping the
  collection or artifact root and never overwrite differing archived copies.
- Staged provider reconstruction defaults to dry-run, forbids staging into
  existing source archives, and rejects provider outputs escaping the staging
  directory. It has no live mode: approved bounded runs reach only an offline
  server on the same machine.

### Known containment limitations

- The path check protects against mistakes and untrusted *content*, not
  untrusted *code*. Raw LaTeX is checked for common file commands
  (`\includegraphics`, `\input`, `\include`, and similar), but TeX can build a
  file name in ways no scan can see.
- Paths are checked immediately before rendering. A process that swaps a file
  for a symlink between the check and the read is not detected.
- `http:` and `https:` images are not files and are not refused; Pandoc may fetch
  them. Materialize remote images to keep a build offline.
- A WordPress media plan (`package_wordpress_media.py`) names its source files
  explicitly, including absolute paths. Approving the plan approves those files.
- Collection extensions (`shared/extensions/*.py`), Lua print hooks
  (`shared/pandoc/print_extensions.lua`), and `manifest_adapter` scripts execute
  code during builds. **Build only collections you trust.**

## Licensing boundary

- Covered engine files are licensed under [MPL-2.0](../LICENSE).
- MPL-2.0 does not extend to separate collections, inputs, or rendered
  publication outputs; third-party content retains its own terms.
- Bundled Liberation fonts (SIL OFL 1.1) and Python dependencies (`pypdf`,
  `pypdfium2`, `ReportLab`, `Pillow`, etc.) retain their respective licenses
  documented in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
- Pandoc, LibreOffice, and TeX engines are external programs and are not
  redistributed by BookWorks.

## Reporting vulnerabilities

Report security vulnerabilities privately through the repository host's
security advisory feature as documented in [SECURITY.md](../SECURITY.md). Do
not disclose exploit details, credentials, or private data in public issues.
