# Historical newspapers and public archives

**Status:** assessment and recording convention. BookWorks has **no adapter**
for any archive on this page. What works today is listed first; the adapters
below it are proposals.

## What works today

| Need | Use |
|---|---|
| Save one known public file by URL | The `public-document` provider, `download_document`, with `allowed_hosts` |
| Save a page found in a browser | The `manual` provider, or `source_intake.py` |
| Record identifiers, rights, OCR, and citations | Source-document and extraction records, as shown in `examples/evidence` |

`public-document` keeps the exact response under a name derived from its
SHA-256. It does not search, follow result pages, or know an archive's rate
limit, so space the jobs yourself and read the archive's terms first.

## Capability matrix

Checked against each source's own public documentation on 2027-01-01. No search
or data endpoint was called and no key was requested. "Not stated" means the
pages read do not say; "not verified" means the page could not be read. Check
again before building anything.

| Source | Documented API | Key | Limits | Identifiers and text | Terms that matter |
|---|---|---|---|---|---|
| [Library of Congress](https://www.loc.gov/apis/json-and-yaml/), including Chronicling America | Yes: JSON and YAML, [text services](https://www.loc.gov/apis/micro-services/text-services/), IIIF images. The older Chronicling America API ended; since 2025 the collection is served [only through loc.gov](https://www.loc.gov/apis/additional-apis/chronicling-america-api/). | None | [20 JSON requests a minute, 150 for text and images; one-hour block](https://www.loc.gov/apis/json-and-yaml/working-within-limits/). The [legal page](https://www.loc.gov/legal/) asks for no more than 10 a minute. | LCCN, date, and edition in the [resource path](https://www.loc.gov/apis/json-and-yaml/requests/endpoints/); plain text and ALTO XML | The user must determine copyright for each item. Newspaper coverage dates and rights page: not verified. |
| [National Archives Catalog](https://www.archives.gov/research/catalog/help/api) | Yes, version 2 | Required, by email | 10,000 queries a month | Object metadata and extracted text; field names not verified | **"Please do not cache or store any content returned by the API."** A disclaimer must be shown. Bulk data is offered separately on AWS. |
| [DPLA](https://github.com/dpla/api) | Yes: metadata only, pointing to the holding institution | Required, according to search results | Not verified | Not verified | Policies not verified; the documentation site refused automated reading |
| [Internet Archive](https://archive.org/developers/md-read.html) | Yes: item metadata as JSON | Not stated for reading | No number; [honor `Retry-After` and identify the client](https://archive.org/developers/bots.html) | Item identifier; MD5 and SHA-1 per file; [OCR engine and version recorded](https://archive.org/developers/ocr.html) | Rights vary by item. Terms of use: not verified. |
| [Portal to Texas History](https://texashistory.unt.edu/api/) | Yes: OAI-PMH, IIIF, OpenSearch | None | Not stated | ARK; OCR not stated | Linked terms not read |
| [Georgia Historic Newspapers](https://gahistoricnewspapers.galileo.usg.edu/about/api) | Yes: OpenSearch JSON, IIIF, bulk OCR (Open ONI software) | None | Not stated | LCCN, date, edition, sequence; OCR text and XML | Linked copyright page not read |
| [Nebraska Newspapers](https://nebnewspapers.unl.edu/about) | Not verified. Search results say it runs Open ONI, which suggests the same interface as Georgia. | Not verified | Not verified | Not verified | Not verified |
| [Colorado Historic Newspapers](https://www.coloradohistoricnewspapers.org/) | None found | Not verified | Not verified | Not verified | Search results quote the site as requiring written permission for reuse in databases and products. **Manual use only.** |
| [BLM General Land Office Records](https://www.blm.gov/services/land-records/glo) | Not verified. An older XML service is described elsewhere; the site was replaced in 2026. | Not verified | Not verified | Not verified | Not verified |
| [USGS historical topographic maps](https://www.usgs.gov/programs/national-geospatial-program/historical-topographic-maps-preserving-past) | [One API, TNMAccess](https://www.usgs.gov/faqs/there-api-accessing-national-map-data), covers National Map downloads; whether it lists these maps was not verified | Not stated | Not stated | Scanned maps, 1884 to 2006, as GeoPDF and GeoTIFF; no OCR | Free download; page images marked public domain |

No cost is stated for any API above. That is not the same as a promise that it
is free.

## Proposed adapters, in order

1. **Library of Congress.** Strongest fit: no key, published limits, stable
   page-level identifiers, and OCR with word coordinates. Design for 10 requests
   a minute, the stricter of the two figures. Start with fetching a known issue
   page, not search.
2. **Open ONI sites, one adapter with a configured host.** Georgia is documented.
   Add another state only after its own documentation and terms are read.
3. **Internet Archive, known items only.** Its file checksums and recorded OCR
   version suit the evidence model. Read the terms of use first.
4. **USGS historical maps**, if TNMAccess is confirmed to list them.

Not recommended now:

- **National Archives Catalog API.** Its no-storage term conflicts with keeping
  the exact response as evidence. Ask the Archives in writing, or record the
  identifier and save the digitized object by hand.
- **DPLA.** Useful for finding material, but the evidence lives elsewhere.
- **Colorado Historic Newspapers and BLM.** Use them in a browser under their
  terms unless an interface and permission are confirmed.

An adapter needs a provider and example job for each operation, offline parser
tests, enforced network limits (#7), and a check of the source's terms at the
time it is written.

## Recording evidence, OCR, and interpretation

Three different things, kept in three places. `examples/evidence` has a complete
invented newspaper page.

| Layer | Record | Rule |
|---|---|---|
| Evidence | Source document for the page image | Exact bytes, checksum, archive identifiers, retrieval time, and rights as checked on a date |
| Machine reading | A separate source document for the OCR text | Names the engine, version, and who ran it, and the checksum of the image it was read from. Errors stay as they are. |
| Claims | `extraction/processed/*.yml` | Each claim has an `assertion_type` and cites a source and page. |

- What a newspaper printed is a `factual_assertion`: evidence that it was
  reported, not that it happened.
- A conclusion is an `editorial_interpretation`. It uses `date_inferred`, never
  `date_observed`, and says what would confirm it.
- Quote the page from a human reading of the image. Cite OCR separately and mark
  it `unverified` until someone compares them.
- Record the page sequence in the archive's own numbering. The printed page
  number can differ.

`make validate` checks record structure, that citations name known sources, and
checksums when the workspace is configured. It does not check quotes against
text, compare an OCR record with its image, or judge an interpretation; the
example's tests do that for the example only.
