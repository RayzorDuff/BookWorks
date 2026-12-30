# BookWorks

A publishing and knowledge-stewardship engine. It builds versioned, profiled
publications (DOCX, PDF, HTML) from Markdown and YAML, with source provenance,
external evidence storage, property and map tooling, and delivery packaging.

Current framework version: **1.0.0**.
Formal releases are identified by reviewed Git tags.

## Engine and collections

The engine holds code. Your publications live in a separate **collection**
directory with its own history and access control.

```bash
make setup
make test        # offline, no credentials
make examples    # validate and build the synthetic examples
```

A collection's own `Makefile` is two lines:

```make
ENGINE ?= ../BookWorks
include $(ENGINE)/collection.mk
```

Building needs Python 3.11+, `pandoc`, and LibreOffice (or XeLaTeX/LuaLaTeX for print PDFs).

See [the documentation index](docs/README.md), [getting started](docs/GETTING_STARTED.md),
[the collection contract](docs/COLLECTIONS.md), [releasing](docs/RELEASING.md),
[examples](examples/README.md), and [contributing](CONTRIBUTING.md).

## License

[MPL-2.0](LICENSE). Your publications, inputs and outputs are not licensed by
this engine merely because it renders them; third-party material inside them
keeps its own terms.
