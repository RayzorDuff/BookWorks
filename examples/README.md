# Examples

All content is invented. No credentials, private data or network are needed.

| Collection | Shows |
|---|---|
| `minimal-collection` | discovery, validation, HTML build |
| `property-atlas` | profiles, DOCX/PDF/HTML, catalogs, a collection renderer, areas of interest, parcel-map configuration, one dry-run acquisition job per registered provider operation |
| `evidence` | email message and attachment as external sources, provenance records, a generated source index |
| `print-collection` | composite volume assembly, paperback cover generation, and print preflight (`run.py`) |

From the engine directory:

```bash
make setup
make examples     # validate and build each collection
make test         # includes dry runs with network access blocked
make smoke        # optional: two bounded public requests
```

To use a collection's sources, copy `bookworks.local.example.yml` to
`.bookworks.local.yml` and set the absolute path.

[`coverage.yml`](coverage.yml) maps each capability and provider operation to its
example and tests, and lists what is not exercised.
