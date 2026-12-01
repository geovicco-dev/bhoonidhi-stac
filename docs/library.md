# The reference library

The STAC API carries a small reference library on the satellites in the archive and on remote sensing basics. Each fact in it quotes the document it comes from. The explorer's chat agent answers remote sensing questions from these pages rather than from what the model remembers, and anyone can read the same pages at `/library`.

## What is in it

There are 65 pages, built on 327 sources:

- 29 sensor fact sheets, one for each sensor family, which together cover all 79 collections. A sheet gives the sensor's bands or radar modes, its swath, orbit and revisit, what each product level in the archive means, and what the sensor is used for.
- 16 concept pages on the basics, such as the electromagnetic spectrum, resolution, processing levels, radar basics and polarisation.
- 14 use pages, such as floods, agriculture, fires and ground deformation. Each gives an overview, says which data in the archive suits the use, and points to the methods and guides to read next. The pages describe the sources; they do not give advice of their own.
- 5 guides to the tools: the STAC API, the explorer, the MCP server, downloading with `bhd`, and how Bhoonidhi data is obtained (free, on order or priced).
- 1 page on data the archive does not hold, such as hyperspectral, lidar and L-band radar, with where to find it.

The sensor sheets also write into the collection records. A collection's description gains one sentence on its sensor, its keywords say what the sensor sees (optical, radar, thermal and so on), and optical and radar collections carry the STAC eo and sar fields for their bands and modes.

## Reading it

`GET /library` lists every page with its title and summary. `GET /library/{id}` returns a concept, use or guide page, and `GET /library/sensors/{id}` returns a sensor's fact sheet. Each page comes as JSON with a `markdown` field. Every sentence ends with numbered references, and the list of sources at the end gives each one's title, publisher and address.

The pages are built from the TOML files in `src/bhoonidhi_stac/data/library/`, which are meant to be read and edited by hand:

- `sources.toml` lists every source once: its title, publisher, address, licence, the date it was read, and the checksum of the copy that was read. When a copy was taken from a machine address such as an API, `url` is the page a reader opens and `fetched_from` is where the copy came from.
- `sensors/<id>.toml` holds one fact sheet. `collections` names the collections it covers.
- `topics/<id>.toml` holds one concept, use or guide page, as sections of sentences.
- `spectrum.toml` holds the spectral regions and STAC band names used to label each sensor's bands.

## How a fact is checked

Every fact carries `cite`, a list of the sources it rests on, each with a quote in the source's own words:

```toml
[[section.sentence]]
text = "Smooth open water reflects radar energy away from the satellite, so it looks dark in radar images."
cite = [{ source = "nrsc-flood-affected-area-atlas", quote = "SAR images are also particularly good at identifying open water - which looks black in most images." }]
```

Three checks keep the library honest. The tests run `library.problems()`, which fails when a fact has no cite, a cite names a source that is not in `sources.toml`, a collection has no fact sheet, or a field is malformed. The quote check reads the saved copy of every source, confirms its checksum, and finds each quote in it:

```sh
uv run python scripts/check_library_sources.py quotes <folder of saved copies>
```

The link check opens every source's address and fails when one does not load:

```sh
uv run python scripts/check_library_sources.py links
```

The quote check ignores spacing, case, markup and typographic variants such as curly quotes, so a table row that a PDF splits across lines still matches. The link check counts two cases as loading, because both open in a browser: a server that leaves out part of its certificate chain, and a page behind Cloudflare's check for scripts.

## Adding to it

1. Save a copy of the source in the folder of saved copies, under a group folder, and save its text beside it (`<name>.pdf.txt` for a PDF, `<name>.html.md` for a web page).
2. Add the source to `sources.toml` with its address, publisher, licence, reading date and the copy's sha256 checksum. Prefer the operator's own document (`primary = true`) over a secondary summary.
3. Add the fact to the sheet or page it belongs to, with the quote that supports it. When two sources disagree, record both values in a `note` and give the operator's handbook precedence.
4. Run the tests and both checks.

A collection added to the archive needs a sensor sheet before the tests pass: either add it to the `collections` of an existing sheet or write a new one.
