"""The remote sensing library the STAC API publishes.

The library lives in ``data/library/`` as TOML files a reviewer can read:

- ``sources.toml``: every source the library uses, with its address, its
  licence and the checksum of the copy that was read (``fetched_from`` names
  the address the copy came from when that is not the page a reader opens);
- ``spectrum.toml``: the spectral regions and the STAC band names, used to
  label each sensor's bands;
- ``sensors/<id>.toml``: one fact sheet per sensor family, naming the
  collections it covers;
- ``topics/<id>.toml``: pages on concepts, uses, data the archive does not
  hold, and the tools around the STAC API.

Every fact carries ``cite``: a list of ``{source, quote}``, where ``quote`` is
the source's own words. ``problems()`` lists every rule a file breaks; the
tests require that it finds none. ``scripts/check_library_sources.py`` checks
that every source's address loads and that every quote is in the copy that was
read.

A sensor sheet's fields: ``summary``, ``instrument``, ``band`` (optical and
thermal; ``resolution_m`` or a ``resolution`` text, and ``collections`` when a
band differs between satellites), ``radar`` with its ``mode`` list (``short``
is the mode name written into the record as ``sar:instrument_mode``;
``polarisations`` are written as ``sar:polarizations`` only when they are what
that collection's scenes hold, otherwise the operator's list goes in
``polarisation_note``), ``swath``, ``revisit``, ``orbit``, ``use``,
``product`` (by collection when it differs), ``note`` (where sources differ),
``not_found`` (what no source states) and ``read_more`` (source ids).

Registering a collection writes its sensor's facts into the collection record
(``collection_fields``); the API serves the pages under ``/library``
(``index``, ``sensor_page``, ``topic_page``).
"""

from __future__ import annotations

import re
import tomllib
from functools import cache
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Any

EO_SCHEMA = "https://stac-extensions.github.io/eo/v1.1.0/schema.json"
SAR_SCHEMA = "https://stac-extensions.github.io/sar/v1.0.0/schema.json"

KINDS = ("optical", "optical and thermal", "thermal", "radar")
TOPIC_KINDS = ("concept", "use", "gaps", "guide")

# Words added to a collection's keywords by the kind of sensor it is.
_KIND_WORDS = {
    "optical": ["optical"],
    "optical and thermal": ["optical", "thermal"],
    "thermal": ["thermal"],
    "radar": ["radar", "SAR", "microwave"],
}

_ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _root() -> Traversable:
    return resources.files("bhoonidhi_stac").joinpath("data/library")


def _read(entry: Traversable) -> dict[str, Any]:
    return tomllib.loads(entry.read_text(encoding="utf-8"))


def _folder(name: str) -> dict[str, dict[str, Any]]:
    """Every TOML file in a library folder, by its file name without ``.toml``."""
    folder = _root().joinpath(name)
    if not folder.is_dir():
        return {}
    files = sorted(
        (e for e in folder.iterdir() if e.name.endswith(".toml")), key=lambda e: e.name
    )
    return {e.name.removesuffix(".toml"): _read(e) for e in files}


@cache
def sources() -> dict[str, dict[str, Any]]:
    """Every source by its id."""
    entry = _root().joinpath("sources.toml")
    listed = _read(entry).get("source", []) if entry.is_file() else []
    return {s["id"]: s for s in listed}


@cache
def spectrum() -> dict[str, Any]:
    """The spectral regions and STAC band names (``region`` and ``common_name`` lists)."""
    entry = _root().joinpath("spectrum.toml")
    return _read(entry) if entry.is_file() else {"region": [], "common_name": []}


@cache
def sensors() -> dict[str, dict[str, Any]]:
    """Every sensor fact sheet by its id."""
    return _folder("sensors")


@cache
def topics() -> dict[str, dict[str, Any]]:
    """Every topic page by its id."""
    return _folder("topics")


@cache
def _sensor_by_collection() -> dict[str, str]:
    return {c: sid for sid, s in sensors().items() for c in s.get("collections", [])}


def sensor_of(collection_id: str) -> dict[str, Any] | None:
    """The fact sheet covering a collection, or None."""
    sid = _sensor_by_collection().get(collection_id)
    return sensors()[sid] if sid else None


# --- bands and keywords ------------------------------------------------------


def _centre(band: dict[str, Any]) -> float:
    return round((band["min_um"] + band["max_um"]) / 2, 3)


def _within(value: float, entry: dict[str, Any]) -> bool:
    return entry["min_um"] <= value <= entry["max_um"]


def _region(band: dict[str, Any]) -> str | None:
    """The spectral region holding a band's centre, e.g. "near infrared"."""
    centre = _centre(band)
    return next(
        (r["name"] for r in spectrum().get("region", []) if _within(centre, r)), None
    )


def _common_name(band: dict[str, Any]) -> str | None:
    """The STAC eo common name for a band: ``pan`` for a panchromatic band,
    otherwise the first name in the table whose range holds the band's centre."""
    if band.get("panchromatic"):
        return "pan"
    centre = _centre(band)
    return next(
        (
            c["name"]
            for c in spectrum().get("common_name", [])
            if c["name"] != "pan" and _within(centre, c)
        ),
        None,
    )


def _resolution(band: dict[str, Any]) -> str:
    """A band's resolution as written: ``resolution_m`` in metres, or the
    ``resolution`` text when the sources give more than one number."""
    if band.get("resolution_m") is not None:
        return f"{band['resolution_m']:g} m"
    return str(band.get("resolution") or "")


def _bands_here(sensor: dict[str, Any], collection_id: str) -> list[dict[str, Any]]:
    """The bands of a sensor that a collection's scenes have."""
    return [
        b
        for b in sensor.get("band", [])
        if not b.get("collections") or collection_id in b["collections"]
    ]


def _mode_of(sensor: dict[str, Any], collection_id: str) -> dict[str, Any] | None:
    modes = (sensor.get("radar") or {}).get("mode", [])
    return next((m for m in modes if collection_id in m.get("collections", [])), None)


def keywords(sensor: dict[str, Any], collection_id: str) -> list[str]:
    """Search words for a collection: the kind of sensor, the spectral regions
    its bands fall in, panchromatic or multispectral, the radar band, and the
    sheet's own extra keywords."""
    words = list(_KIND_WORDS.get(sensor.get("kind", ""), []))
    bands = _bands_here(sensor, collection_id)
    for b in bands:
        region = _region(b)
        if region and region not in words:
            words.append(region)
    if any(b.get("panchromatic") for b in bands):
        words.append("panchromatic")
    if sum(1 for b in bands if not b.get("panchromatic")) > 1:
        words.append("multispectral")
    radar = sensor.get("radar")
    if radar and radar.get("frequency_band"):
        words.append(f"{radar['frequency_band']}-band")
    for extra in sensor.get("keyword", []):
        if extra["word"] not in words:
            words.append(extra["word"])
    return words


def eo_bands(sensor: dict[str, Any], collection_id: str) -> list[dict[str, Any]]:
    """The collection's bands in the STAC eo extension's shape."""
    out = []
    for b in _bands_here(sensor, collection_id):
        band: dict[str, Any] = {"name": b["name"]}
        common = _common_name(b)
        if common:
            band["common_name"] = common
        band["center_wavelength"] = _centre(b)
        described = f"{b['min_um']:g} to {b['max_um']:g} µm"
        if res := _resolution(b):
            described += f", {res}"
        band["description"] = described
        out.append(band)
    return out


def _plain(text: str) -> str:
    return " ".join(text.split())


def collection_fields(collection_id: str) -> dict[str, Any]:
    """What a collection record takes from its sensor's fact sheet.

    Returns ``keywords``, ``stac_extensions``, ``summaries`` (``eo:bands`` or
    the ``sar:`` fields), ``fields`` (top-level ``bhoonidhi:`` fields),
    ``links`` (the library page and the sheet's primary sources) and
    ``sentence`` (the sheet's summary, for the description). Empty when no
    sheet covers the collection.
    """
    sensor = sensor_of(collection_id)
    if sensor is None:
        return {}
    extensions: list[str] = []
    summaries: dict[str, list[Any]] = {}
    bands = eo_bands(sensor, collection_id)
    if bands:
        extensions.append(EO_SCHEMA)
        summaries["eo:bands"] = bands
    radar = sensor.get("radar")
    if radar:
        extensions.append(SAR_SCHEMA)
        summaries["sar:frequency_band"] = [radar["frequency_band"]]
        if radar.get("center_frequency_ghz") is not None:
            summaries["sar:center_frequency"] = [radar["center_frequency_ghz"]]
        mode = _mode_of(sensor, collection_id)
        if mode:
            if mode.get("short"):
                summaries["sar:instrument_mode"] = [mode["short"]]
            if mode.get("polarisations"):
                summaries["sar:polarizations"] = list(mode["polarisations"])

    fields: dict[str, Any] = {"bhoonidhi:sensing": sensor["kind"]}
    levels = [
        {"product": p.get("product"), "meaning": _plain(p["meaning"])}
        for p in sensor.get("product", [])
        if not p.get("collections") or collection_id in p["collections"]
    ]
    if levels:
        fields["bhoonidhi:product_levels"] = levels
    uses = [_plain(u["text"]) for u in sensor.get("use", [])]
    if uses:
        fields["bhoonidhi:uses"] = uses

    links = [
        {
            "rel": "describedby",
            "href": f"library/sensors/{sensor['id']}",
            "type": "application/json",
            "title": f"{sensor['title']}: fact sheet with its sources",
        }
    ]
    for sid in sensor.get("read_more", []):
        s = sources()[sid]
        links.append(
            {
                "rel": "about",
                "href": s["url"],
                "title": f"{s['title']} ({s['publisher']})",
            }
        )

    return {
        "keywords": keywords(sensor, collection_id),
        "stac_extensions": extensions,
        "summaries": summaries,
        "fields": fields,
        "links": links,
        "sentence": _plain(sensor["summary"]["text"]),
    }


# --- pages -------------------------------------------------------------------


class _Notes:
    """Numbers the sources a page cites, in the order they first appear."""

    def __init__(self) -> None:
        self.order: list[str] = []

    def mark(self, cite: list[dict[str, Any]]) -> str:
        nums = []
        for c in cite:
            if c["source"] not in self.order:
                self.order.append(c["source"])
            n = self.order.index(c["source"]) + 1
            if n not in nums:
                nums.append(n)
        return "".join(f"[{n}]" for n in nums)

    def listed(self) -> list[dict[str, Any]]:
        return [
            {
                "n": n,
                "id": sid,
                **{
                    k: sources()[sid][k]
                    for k in ("title", "publisher", "url", "primary")
                },
            }
            for n, sid in enumerate(self.order, start=1)
        ]

    def markdown(self) -> str:
        lines = ["## Sources", ""]
        for s in self.listed():
            kind = "" if s["primary"] else " (secondary source)"
            lines.append(
                f"{s['n']}. [{s['title']}]({s['url']}), {s['publisher']}{kind}"
            )
        return "\n".join(lines)


def _sentence(fact: dict[str, Any], notes: _Notes) -> str:
    return f"{_plain(fact['text'])}{notes.mark(fact['cite'])}"


def span(product_windows: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    """First and last acquisition dates across a collection's products.

    The end is ``None`` while any product is still being acquired, and both
    are ``None`` when the portal gives no start date at all.
    """
    starts = [
        w["operational_start"] for w in product_windows if w.get("operational_start")
    ]
    if not starts:
        return None, None
    ends = [w.get("operational_end") for w in product_windows]
    if any(end is None for end in ends):
        return min(starts), None
    return min(starts), max(end for end in ends if end)


def _in_archive(
    collection_ids: list[str], manifest: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    out = []
    for cid in collection_ids:
        entry = manifest.get(cid)
        if entry is None:
            continue
        windows = entry.get("product_windows") or []
        first, last = span(windows)
        out.append(
            {
                "collection": cid,
                "satellite": entry["satellite"],
                "sensor": entry["sensor"],
                "first": first,
                "last": last,
                "resolution_m": sorted(
                    {w["resolution_m"] for w in windows if w.get("resolution_m")}
                ),
            }
        )
    return out


def _archive_lines(rows: list[dict[str, Any]]) -> list[str]:
    lines = []
    for r in rows:
        span = f"from {r['first']}" if r["first"] else ""
        span += f" to {r['last']}" if r["last"] else (" to today" if r["first"] else "")
        res = ", ".join(f"{m:g}" for m in r["resolution_m"])
        res = f", {res} m" if res else ""
        lines.append(
            f"- {r['satellite']} {r['sensor']} (`{r['collection']}`){res}, {span.strip()}"
        )
    return lines


def sensor_page(sensor_id: str, manifest: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A sensor's fact sheet as a page: its facts, the archive's collections
    and every source cited, numbered."""
    s = sensors()[sensor_id]
    notes = _Notes()
    md = [f"# {s['title']}", "", _sentence(s["summary"], notes), ""]
    inst = s.get("instrument")
    if inst:
        name = (
            inst["name"]
            if inst["acronym"] in inst["name"]
            else f"{inst['name']} ({inst['acronym']})"
        )
        md += [
            f"Instrument: {name}, operated by {inst['operator']}{notes.mark(inst['cite'])}",
            "",
        ]
    rows = _in_archive(s["collections"], manifest)
    md += ["## In this archive", "", *_archive_lines(rows), ""]
    if s.get("band"):
        md += [
            "## Bands",
            "",
            "| Band | Wavelength (µm) | Resolution | Region | Source |",
            "|---|---|---|---|---|",
        ]
        for b in s["band"]:
            name = b["name"] + (
                f" ({', '.join(f'`{c}`' for c in b['collections'])})"
                if b.get("collections")
                else ""
            )
            region = "panchromatic" if b.get("panchromatic") else (_region(b) or "")
            md.append(
                f"| {name} | {b['min_um']:g} to {b['max_um']:g} | {_resolution(b)} | {region} | {notes.mark(b['cite'])} |"
            )
        md.append("")
    radar = s.get("radar")
    if radar:
        line = f"{radar['frequency_band']}-band radar"
        if radar.get("center_frequency_ghz") is not None:
            line += f" at {radar['center_frequency_ghz']:g} GHz"
        if radar.get("wavelength_cm") is not None:
            line += f" (wavelength about {radar['wavelength_cm']:g} cm)"
        md += ["## Radar", "", f"{line}{notes.mark(radar['cite'])}.", ""]
        if radar.get("mode"):
            md += [
                "| Mode | Collections | Resolution | Swath | Polarisations | Incidence | Source |",
                "|---|---|---|---|---|---|---|",
            ]
            for m in radar["mode"]:
                cols = ", ".join(f"`{c}`" for c in m.get("collections", []))
                swath = m.get("swath") or (
                    f"{m['swath_km']:g} km" if m.get("swath_km") is not None else ""
                )
                pols = ", ".join(m.get("polarisations", [])) or m.get(
                    "polarisation_note", ""
                )
                md.append(
                    f"| {m['name']} | {cols} | {m.get('resolution', '')} | {swath} | {pols} | "
                    f"{m.get('incidence', '')} | {notes.mark(m['cite'])} |"
                )
            md.append("")
    facts = [*s.get("swath", []), *[s[k] for k in ("revisit", "orbit") if s.get(k)]]
    if facts:
        md += ["## Coverage", "", *[f"- {_sentence(f, notes)}" for f in facts], ""]
    if s.get("use"):
        md += [
            "## What it is used for",
            "",
            *[f"- {_sentence(u, notes)}" for u in s["use"]],
            "",
        ]
    if s.get("product"):
        md += ["## Products", ""]
        for p in s["product"]:
            name = p.get("product") or "The default product"
            if p.get("collections"):
                name += f" ({', '.join(f'`{c}`' for c in p['collections'])})"
            md.append(f"- {name}: {_plain(p['meaning'])}{notes.mark(p['cite'])}")
        md.append("")
    if s.get("note"):
        md += [
            "## Where sources differ",
            "",
            *[f"- {_sentence(n, notes)}" for n in s["note"]],
            "",
        ]
    if s.get("not_found"):
        md += [
            "## Not stated in the sources found",
            "",
            *[f"- {_plain(x)}" for x in s["not_found"]],
            "",
        ]
    md.append(notes.markdown())
    return {
        "id": s["id"],
        "kind": "sensor",
        "title": s["title"],
        "summary": _plain(s["summary"]["text"]),
        "sensing": s["kind"],
        "collections": rows,
        "markdown": "\n".join(md).strip() + "\n",
        "sources": notes.listed(),
    }


def topic_page(topic_id: str, manifest: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A topic as a page: its sections, the sensor families in the archive
    that match its keywords (one line each, pointing to the family's sheet),
    where to read more, and every source cited, numbered. A section marked
    ``list`` is written one sentence per line."""
    t = topics()[topic_id]
    notes = _Notes()
    md = [f"# {t['title']}", "", _plain(t["summary"]), ""]
    for section in t.get("section", []):
        if section.get("heading"):
            md += [f"## {section['heading']}", ""]
        sentences = [_sentence(s, notes) for s in section.get("sentence", [])]
        md += (
            [f"- {s}" for s in sentences]
            if section.get("list")
            else [" ".join(sentences)]
        ) + [""]
    wanted = set(t.get("related_keywords", []))
    related = sorted(
        cid
        for cid, s in ((c, sensor_of(c)) for c in manifest)
        if s and wanted & set(keywords(s, cid))
    )
    rows = _in_archive(related, manifest)
    if rows:
        md += ["## In this archive", ""]
        by_sheet: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_sheet.setdefault(_sensor_by_collection()[r["collection"]], []).append(r)
        for sid, group in by_sheet.items():
            first = min((r["first"] for r in group if r["first"]), default=None)
            last = (
                None
                if any(r["last"] is None for r in group)
                else max(r["last"] for r in group)
            )
            span = f", {first[:4]} to {last[:4] if last else 'today'}" if first else ""
            n = len(group)
            md.append(
                f"- {sensors()[sid]['title']}: {n} collection{'s' if n > 1 else ''}{span} "
                f"(fact sheet `library/sensors/{sid}`)"
            )
        md.append("")
    if t.get("read_more"):
        md += ["## Read more", ""]
        for r in t["read_more"]:
            src = sources()[r["source"]]
            notes.mark([{"source": r["source"]}])
            md.append(
                f"- [{src['title']}]({src['url']}), {src['publisher']}: {_plain(r['what'])}"
            )
        md.append("")
    md.append(notes.markdown())
    return {
        "id": t["id"],
        "kind": t["kind"],
        "title": t["title"],
        "summary": _plain(t["summary"]),
        "collections": rows,
        "markdown": "\n".join(md).strip() + "\n",
        "sources": notes.listed(),
    }


def index() -> dict[str, Any]:
    """Every page with its kind, title, one-line summary and path."""
    pages = [
        {
            "id": t["id"],
            "kind": t["kind"],
            "title": t["title"],
            "summary": _plain(t["summary"]),
            "href": f"library/{t['id']}",
        }
        for t in topics().values()
    ]
    pages += [
        {
            "id": s["id"],
            "kind": "sensor",
            "title": s["title"],
            "summary": _plain(s["summary"]["text"]),
            "collections": list(s["collections"]),
            "href": f"library/sensors/{s['id']}",
        }
        for s in sensors().values()
    ]
    return {"pages": pages, "sources": len(sources())}


# --- checks ------------------------------------------------------------------


def _cite_problems(where: str, cite: Any) -> list[str]:
    if not isinstance(cite, list) or not cite:
        return [f"{where}: no cite"]
    out = []
    for c in cite:
        if c.get("source") not in sources():
            out.append(f"{where}: unknown source {c.get('source')!r}")
        if not str(c.get("quote", "")).strip():
            out.append(f"{where}: a cite of {c.get('source')!r} has no quote")
    return out


def _source_problems() -> list[str]:
    out = []
    for sid, s in sources().items():
        where = f"sources.toml {sid}"
        if not _ID.match(sid):
            out.append(f"{where}: id must be lower case words joined by hyphens")
        for key in ("title", "publisher", "url", "licence", "read_on"):
            if not str(s.get(key, "")).strip():
                out.append(f"{where}: no {key}")
        if not str(s.get("url", "")).startswith(("https://", "http://")):
            out.append(f"{where}: url is not a web address")
        if "fetched_from" in s and not str(s["fetched_from"]).startswith(
            ("https://", "http://")
        ):
            out.append(f"{where}: fetched_from is not a web address")
        if not isinstance(s.get("primary"), bool):
            out.append(f"{where}: primary must be true or false")
        if not _SHA256.match(str(s.get("sha256", ""))):
            out.append(f"{where}: sha256 is not a checksum")
    return out


def _sensor_problems(manifest: dict[str, dict[str, Any]]) -> list[str]:
    out = []
    covered: dict[str, str] = {}
    for sid, s in sensors().items():
        where = f"sensors/{sid}.toml"
        if s.get("id") != sid:
            out.append(f"{where}: id must equal the file name")
        if s.get("kind") not in KINDS:
            out.append(f"{where}: kind must be one of {', '.join(KINDS)}")
        if not s.get("collections"):
            out.append(f"{where}: names no collections")
        for cid in s.get("collections", []):
            if cid not in manifest:
                out.append(f"{where}: collection {cid!r} is not in the manifest")
            if cid in covered:
                out.append(
                    f"{where}: collection {cid!r} is also in sensors/{covered[cid]}.toml"
                )
            covered[cid] = sid
        out += _cite_problems(f"{where} summary", (s.get("summary") or {}).get("cite"))
        if s.get("instrument"):
            out += _cite_problems(f"{where} instrument", s["instrument"].get("cite"))
        optical = s.get("kind") != "radar"
        if optical and not s.get("band"):
            out.append(f"{where}: an optical or thermal sensor needs its bands")
        if not optical and not (s.get("radar") or {}).get("frequency_band"):
            out.append(f"{where}: a radar needs radar.frequency_band")
        for b in s.get("band", []):
            if not b["min_um"] < b["max_um"]:
                out.append(f"{where} band {b['name']}: min_um must be below max_um")
            out += _cite_problems(f"{where} band {b['name']}", b.get("cite"))
        radar = s.get("radar")
        if radar:
            out += _cite_problems(f"{where} radar", radar.get("cite"))
            for m in radar.get("mode", []):
                out += _cite_problems(f"{where} radar mode {m['name']}", m.get("cite"))
                for cid in m.get("collections", []):
                    if cid not in s.get("collections", []):
                        out.append(
                            f"{where} radar mode {m['name']}: {cid!r} is not one of the sheet's collections"
                        )
        for name in ("swath", "use", "product", "keyword", "note"):
            for i, fact in enumerate(s.get(name, []), start=1):
                out += _cite_problems(f"{where} {name} {i}", fact.get("cite"))
        for name in ("revisit", "orbit"):
            if s.get(name):
                out += _cite_problems(f"{where} {name}", s[name].get("cite"))
        for i, p in enumerate(s.get("product", []), start=1):
            for cid in p.get("collections", []):
                if cid not in s.get("collections", []):
                    out.append(
                        f"{where} product {i}: {cid!r} is not one of the sheet's collections"
                    )
        for b in s.get("band", []):
            for cid in b.get("collections", []):
                if cid not in s.get("collections", []):
                    out.append(
                        f"{where} band {b['name']}: {cid!r} is not one of the sheet's collections"
                    )
            if b.get("resolution_m") is not None and not isinstance(
                b["resolution_m"], (int, float)
            ):
                out.append(
                    f"{where} band {b['name']}: resolution_m must be a number; put text in resolution"
                )
        for rid in s.get("read_more", []):
            if rid not in sources():
                out.append(f"{where}: read_more names unknown source {rid!r}")
    for cid in manifest:
        if cid not in covered:
            out.append(f"collection {cid!r} has no sensor fact sheet")
    return out


def _topic_problems() -> list[str]:
    out = []
    for tid, t in topics().items():
        where = f"topics/{tid}.toml"
        if t.get("id") != tid:
            out.append(f"{where}: id must equal the file name")
        if t.get("kind") not in TOPIC_KINDS:
            out.append(f"{where}: kind must be one of {', '.join(TOPIC_KINDS)}")
        for key in ("title", "summary"):
            if not str(t.get(key, "")).strip():
                out.append(f"{where}: no {key}")
        if not t.get("section"):
            out.append(f"{where}: has no sections")
        for i, section in enumerate(t.get("section", []), start=1):
            for j, sentence in enumerate(section.get("sentence", []), start=1):
                out += _cite_problems(
                    f"{where} section {i} sentence {j}", sentence.get("cite")
                )
        for r in t.get("read_more", []):
            if r.get("source") not in sources():
                out.append(
                    f"{where}: read_more names unknown source {r.get('source')!r}"
                )
            if not str(r.get("what", "")).strip():
                out.append(
                    f"{where}: a read_more entry says nothing about {r.get('source')!r}"
                )
    return out


def _spectrum_problems() -> list[str]:
    out = []
    for name in ("region", "common_name"):
        for entry in spectrum().get(name, []):
            out += _cite_problems(
                f"spectrum.toml {name} {entry.get('name')}", entry.get("cite")
            )
    return out


def problems(manifest: dict[str, dict[str, Any]]) -> list[str]:
    """Every rule a library file breaks, as plain sentences. ``manifest`` maps
    each collection id to its manifest entry."""
    return [
        *_source_problems(),
        *_spectrum_problems(),
        *_sensor_problems(manifest),
        *_topic_problems(),
    ]
