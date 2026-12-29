# Third-party notices

## Bundled files

| Component | Licence | Location |
|---|---|---|
| Liberation fonts 2.1.5 (Serif Regular, Bold, Italic; Sans Regular, Bold), Copyright (c) 2010 Google Corporation and (c) 2012 Red Hat, Inc. | SIL Open Font License 1.1 | `shared/fonts/liberation/` with its `LICENSE` |

The fonts stay under the OFL, not the engine's MPL-2.0. They are shipped
unmodified; a modified copy must not use the reserved names. Generated PDFs
embed subsets of them; the OFL does not extend to documents.

## Python dependencies

Installed from `requirements.txt`, not redistributed here. Each keeps its own
licence.

| Package | Licence | Used for |
|---|---|---|
| pypdf | BSD-3-Clause | editing PDFs |
| pypdfium2 | BSD-3-Clause or Apache-2.0; its wheels bundle PDFium and third-party libraries under their own permissive licences | reading and rendering PDFs |
| ReportLab (open-source toolkit) | BSD | drawing PDFs |
| Pillow | MIT-CMU | images |

Anyone redistributing a bundle that contains the pypdfium2 wheel must include
the licence files the wheel carries in its `dist-info/licenses` directory.

Pandoc and LibreOffice are external programs, not distributed here. Other
dependencies listed in `requirements.txt` keep their own licences.

Public data providers have their own terms and attribution requirements.
