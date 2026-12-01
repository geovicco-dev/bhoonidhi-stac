"""The remote sensing library: what registering writes into a collection
record, the checks every library file must pass, and the /library pages."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI, HTTPException, Request

from bhoonidhi_stac import library
from bhoonidhi_stac.api import library as library_api
from bhoonidhi_stac.collections import INDIA_AOI, load_manifest
from bhoonidhi_stac.ops.register_collections import build_stac_collection

CITE = [{"source": "handbook", "quote": "the handbook's words"}]

SOURCES = {
    "handbook": {
        "id": "handbook",
        "title": "A Data Users' Handbook",
        "publisher": "NRSC",
        "url": "https://example.org/h.pdf",
        "primary": True,
        "licence": "not stated",
        "read_on": "2026-11-30",
        "sha256": "a" * 64,
    },
}
SPECTRUM = {
    "region": [
        {"name": "visible", "min_um": 0.4, "max_um": 0.7, "cite": CITE},
        {"name": "near infrared", "min_um": 0.7, "max_um": 1.3, "cite": CITE},
        {"name": "thermal infrared", "min_um": 8.0, "max_um": 15.0, "cite": CITE},
    ],
    "common_name": [
        {"name": "green", "min_um": 0.5, "max_um": 0.6, "cite": CITE},
        {"name": "red", "min_um": 0.6, "max_um": 0.7, "cite": CITE},
        {"name": "pan", "min_um": 0.5, "max_um": 0.7, "cite": CITE},
        {"name": "nir", "min_um": 0.75, "max_um": 1.0, "cite": CITE},
        {"name": "lwir11", "min_um": 10.5, "max_um": 11.5, "cite": CITE},
    ],
}
LISS4 = {
    "id": "liss4",
    "title": "LISS-IV on ResourceSat-2",
    "kind": "optical",
    "collections": ["resourcesat-2-liss4-mx70"],
    "summary": {"text": "A high resolution multispectral camera.", "cite": CITE},
    "band": [
        {
            "name": "B2",
            "min_um": 0.52,
            "max_um": 0.59,
            "resolution_m": 5.8,
            "cite": CITE,
        },
        {
            "name": "B3",
            "min_um": 0.62,
            "max_um": 0.68,
            "resolution_m": 5.8,
            "cite": CITE,
        },
        {
            "name": "B4",
            "min_um": 0.77,
            "max_um": 0.86,
            "resolution_m": 5.8,
            "cite": CITE,
        },
    ],
    "use": [{"text": "Crop discrimination", "cite": CITE}],
    "product": [
        {
            "product": None,
            "meaning": "Radiometrically and geometrically corrected.",
            "cite": CITE,
        }
    ],
    "read_more": ["handbook"],
}
S1 = {
    "id": "s1",
    "title": "C-band SAR on Sentinel-1A",
    "kind": "radar",
    "collections": ["sentinel-1a-sar-iw"],
    "summary": {"text": "An imaging radar.", "cite": CITE},
    "radar": {
        "frequency_band": "C",
        "center_frequency_ghz": 5.405,
        "wavelength_cm": 5.55,
        "cite": CITE,
        "mode": [
            {
                "name": "Interferometric Wide swath (IW)",
                "short": "IW",
                "collections": ["sentinel-1a-sar-iw"],
                "resolution": "5 m by 20 m",
                "swath": "250 km",
                "polarisations": ["VV", "VH"],
                "cite": CITE,
            }
        ],
    },
    "product": [
        {
            "product": "GRD",
            "meaning": "Detected amplitude on a ground grid.",
            "cite": CITE,
        },
        {
            "product": "SLC",
            "meaning": "Amplitude and phase in slant range.",
            "cite": CITE,
        },
    ],
}
TOPIC = {
    "id": "radar-basics",
    "kind": "concept",
    "title": "Radar",
    "summary": "What radar sees.",
    "related_keywords": ["radar"],
    "section": [
        {
            "heading": "What it is",
            "sentence": [{"text": "Radar sends its own signal.", "cite": CITE}],
        }
    ],
    "read_more": [{"source": "handbook", "what": "The whole story."}],
}
MANIFEST = {
    "resourcesat-2-liss4-mx70": {
        "collection_id": "resourcesat-2-liss4-mx70",
        "satellite": "ResourceSat-2",
        "sensor": "LISS4(MX70)",
        "access_level": "OnOrder",
        "product_windows": [
            {
                "token": "",
                "operational_start": "2011-04-20",
                "operational_end": None,
                "resolution_m": 5.8,
            }
        ],
    },
    "sentinel-1a-sar-iw": {
        "collection_id": "sentinel-1a-sar-iw",
        "satellite": "Sentinel-1A",
        "sensor": "SAR(IW)",
        "access_level": "DirectDownload",
        "product_windows": [
            {
                "token": "GRD",
                "operational_start": "2014-10-03",
                "operational_end": None,
                "resolution_m": 20.0,
            },
            {
                "token": "SLC",
                "operational_start": "2014-10-03",
                "operational_end": None,
                "resolution_m": 20.0,
            },
        ],
    },
}


@pytest.fixture
def small(monkeypatch):
    """A library of two sensors and one topic in place of the real one."""
    monkeypatch.setattr(library, "sources", lambda: SOURCES)
    monkeypatch.setattr(library, "spectrum", lambda: SPECTRUM)
    monkeypatch.setattr(library, "sensors", lambda: {"liss4": LISS4, "s1": S1})
    monkeypatch.setattr(library, "topics", lambda: {"radar-basics": TOPIC})
    monkeypatch.setattr(
        library,
        "_sensor_by_collection",
        lambda: {"resourcesat-2-liss4-mx70": "liss4", "sentinel-1a-sar-iw": "s1"},
    )


def test_an_optical_collection_gets_its_bands_and_search_words(small):
    c = build_stac_collection(MANIFEST["resourcesat-2-liss4-mx70"], INDIA_AOI)
    assert c["keywords"] == ["optical", "visible", "near infrared", "multispectral"]
    assert c["stac_extensions"] == [library.EO_SCHEMA]
    assert c["summaries"]["eo:bands"][0] == {
        "name": "B2",
        "common_name": "green",
        "center_wavelength": 0.555,
        "description": "0.52 to 0.59 µm, 5.8 m",
    }
    assert [b["common_name"] for b in c["summaries"]["eo:bands"]] == [
        "green",
        "red",
        "nir",
    ]
    assert c["bhoonidhi:sensing"] == "optical"
    assert c["bhoonidhi:product_levels"] == [
        {"product": None, "meaning": "Radiometrically and geometrically corrected."}
    ]
    assert c["bhoonidhi:uses"] == ["Crop discrimination"]
    assert c["description"].endswith("A high resolution multispectral camera.")
    sheet, handbook = c["links"][1:]
    assert sheet == {
        "rel": "describedby",
        "href": "library/sensors/liss4",
        "type": "application/json",
        "title": "LISS-IV on ResourceSat-2: fact sheet with its sources",
    }
    assert handbook == {
        "rel": "about",
        "href": "https://example.org/h.pdf",
        "title": "A Data Users' Handbook (NRSC)",
    }


def test_a_radar_collection_gets_its_band_frequency_mode_and_polarisations(small):
    c = build_stac_collection(MANIFEST["sentinel-1a-sar-iw"], INDIA_AOI)
    assert c["keywords"] == ["radar", "SAR", "microwave", "C-band"]
    assert c["stac_extensions"] == [library.SAR_SCHEMA]
    s = c["summaries"]
    assert (
        s["sar:frequency_band"],
        s["sar:center_frequency"],
        s["sar:instrument_mode"],
        s["sar:polarizations"],
    ) == (["C"], [5.405], ["IW"], ["VV", "VH"])
    assert "eo:bands" not in s
    assert [lv["product"] for lv in c["bhoonidhi:product_levels"]] == ["GRD", "SLC"]


def test_a_collection_with_no_fact_sheet_is_built_as_before(small):
    entry = {**MANIFEST["sentinel-1a-sar-iw"], "collection_id": "sentinel-1b-sar-iw"}
    c = build_stac_collection(entry, INDIA_AOI)
    assert (
        "keywords" not in c
        and "stac_extensions" not in c
        and "bhoonidhi:sensing" not in c
    )
    assert len(c["links"]) == 1


def test_a_panchromatic_band_is_named_pan(small, monkeypatch):
    pan = {
        **LISS4,
        "band": [
            {
                "name": "PAN",
                "min_um": 0.5,
                "max_um": 0.75,
                "panchromatic": True,
                "cite": CITE,
            }
        ],
    }
    monkeypatch.setattr(library, "sensors", lambda: {"liss4": pan, "s1": S1})
    fields = library.collection_fields("resourcesat-2-liss4-mx70")
    assert fields["summaries"]["eo:bands"][0]["common_name"] == "pan"
    assert fields["keywords"] == ["optical", "visible", "panchromatic"]


def test_the_checks_find_nothing_wrong_with_a_good_library(small):
    assert library.problems(MANIFEST) == []


def test_the_checks_name_every_broken_rule(small, monkeypatch):
    bad = {
        **LISS4,
        "kind": "hyperspectral",
        "band": [{"name": "B9", "min_um": 0.9, "max_um": 0.8, "cite": []}],
    }
    monkeypatch.setattr(
        library, "sensors", lambda: {"liss4": bad, "s1": {**S1, "collections": []}}
    )
    monkeypatch.setattr(
        library,
        "sources",
        lambda: {**SOURCES, "Bad Id": {**SOURCES["handbook"], "sha256": "x"}},
    )
    found = library.problems(MANIFEST)
    assert (
        "sensors/liss4.toml: kind must be one of optical, optical and thermal, thermal, radar"
        in found
    )
    assert "sensors/liss4.toml band B9: min_um must be below max_um" in found
    assert "sensors/liss4.toml band B9: no cite" in found
    assert "sensors/s1.toml: names no collections" in found
    assert "collection 'sentinel-1a-sar-iw' has no sensor fact sheet" in found
    assert "sources.toml Bad Id: id must be lower case words joined by hyphens" in found
    assert "sources.toml Bad Id: sha256 is not a checksum" in found


def test_a_cite_must_name_a_known_source_and_quote_it(small, monkeypatch):
    topic = {
        **TOPIC,
        "section": [
            {"sentence": [{"text": "x", "cite": [{"source": "nowhere", "quote": ""}]}]}
        ],
    }
    monkeypatch.setattr(library, "topics", lambda: {"radar-basics": topic})
    found = library.problems(MANIFEST)
    assert (
        "topics/radar-basics.toml section 1 sentence 1: unknown source 'nowhere'"
        in found
    )
    assert (
        "topics/radar-basics.toml section 1 sentence 1: a cite of 'nowhere' has no quote"
        in found
    )


def test_a_sensor_page_numbers_its_sources_and_lists_the_archive(small):
    page = library.sensor_page("s1", MANIFEST)
    assert page["kind"] == "sensor" and page["sensing"] == "radar"
    assert (
        "C-band radar at 5.405 GHz (wavelength about 5.55 cm)[1]." in page["markdown"]
    )
    assert (
        "- Sentinel-1A SAR(IW) (`sentinel-1a-sar-iw`), 20 m, from 2014-10-03 to today"
        in page["markdown"]
    )
    assert "- GRD: Detected amplitude on a ground grid.[1]" in page["markdown"]
    assert page["sources"] == [
        {
            "n": 1,
            "id": "handbook",
            "title": "A Data Users' Handbook",
            "publisher": "NRSC",
            "url": "https://example.org/h.pdf",
            "primary": True,
        }
    ]
    assert (
        page["markdown"]
        .rstrip()
        .endswith("1. [A Data Users' Handbook](https://example.org/h.pdf), NRSC")
    )


def test_a_topic_page_lists_the_collections_its_keywords_match(small):
    page = library.topic_page("radar-basics", MANIFEST)
    assert page["markdown"].startswith(
        "# Radar\n\nWhat radar sees.\n\n## What it is\n\nRadar sends its own signal.[1]"
    )
    assert [r["collection"] for r in page["collections"]] == ["sentinel-1a-sar-iw"]
    assert (
        "- [A Data Users' Handbook](https://example.org/h.pdf), NRSC: The whole story."
        in page["markdown"]
    )


def _request(path: str) -> Request:
    app = FastAPI()
    # What StacApi sets, and get_base_url reads.
    app.state.router_prefix = ""
    return Request(
        {
            "type": "http",
            "scheme": "http",
            "server": ("testserver", 80),
            "path": path,
            "app": app,
            "headers": [],
            "root_path": "",
            "query_string": b"",
            "method": "GET",
        }
    )


def _body(response) -> dict:
    return json.loads(bytes(response.body))


def test_the_library_pages_are_served_with_their_addresses(small, monkeypatch):
    monkeypatch.setattr(library_api, "_manifest", lambda: MANIFEST)
    index = library_api.library_index(_request("/library"))
    assert (
        index.status_code == 200
        and index.headers["cache-control"] == "public, max-age=3600"
    )
    hrefs = {p["id"]: p["href"] for p in _body(index)["pages"]}
    assert hrefs == {
        "radar-basics": "http://testserver/library/radar-basics",
        "liss4": "http://testserver/library/sensors/liss4",
        "s1": "http://testserver/library/sensors/s1",
    }
    topic = library_api.library_topic("radar-basics", _request("/library/radar-basics"))
    assert _body(topic)["title"] == "Radar"
    sheet = library_api.library_sensor("s1", _request("/library/sensors/s1"))
    assert _body(sheet)["links"][0]["href"] == "http://testserver/library/sensors/s1"
    for call, missing in (
        (library_api.library_topic, "nowhere"),
        (library_api.library_sensor, "nowhere"),
    ):
        with pytest.raises(HTTPException) as raised:
            call(missing, _request(f"/library/{missing}"))
        assert raised.value.status_code == 404


def test_the_library_is_routed_beside_the_stac_api():
    app = FastAPI()
    app.include_router(library_api.router)
    assert set(app.openapi()["paths"]) == {
        "/library",
        "/library/sensors/{sensor_id}",
        "/library/{page_id}",
    }


def test_the_real_library_breaks_no_rule():
    manifest = {e["collection_id"]: e for e in load_manifest()}
    assert library.problems(manifest) == []


def test_every_real_collection_gets_its_sensor_s_facts():
    for entry in load_manifest():
        c = build_stac_collection(entry, INDIA_AOI)
        assert c["keywords"], entry["collection_id"]
        assert c["bhoonidhi:sensing"] in library.KINDS, entry["collection_id"]
        assert any(link["rel"] == "describedby" for link in c["links"]), entry[
            "collection_id"
        ]
