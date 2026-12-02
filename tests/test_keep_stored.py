"""Tests for keeping parts of a stored item when an item is loaded again
(``upsert_items`` with ``keep_properties``, ``keep_link_rels`` and
``keep_extensions``).

The unit tests need no database. The integration test runs against a real
pgSTAC when BHX_TEST_PGSTAC_DSN names one (a throwaway database: the test
rewrites one stored item and puts it back), and is skipped otherwise.
"""

from __future__ import annotations

import copy
import os
from urllib.parse import urlparse

import psycopg
import pytest

from bhoonidhi_stac.core.database import DatabaseManager, keep_stored_parts
from bhoonidhi_stac.schemas import DatabaseSchema

PROPERTY = "example:rating"
REL = "example-source"
EXTENSION = "https://example.com/rating/v1.0.0/schema.json"
LINK = {"rel": REL, "href": "https://example.com/record/1", "title": "Source"}
STORED = {
    "properties": {PROPERTY: 7.5},
    "links": [LINK],
    "stac_extensions": [EXTENSION],
}


def new_item():
    return {
        "id": "A",
        "stac_extensions": [],
        "properties": {"other": 1},
        "links": [{"rel": "license", "href": "l"}],
    }


def test_a_loaded_item_gets_the_parts_it_lacks():
    item = keep_stored_parts(new_item(), STORED)
    assert item["properties"] == {"other": 1, PROPERTY: 7.5}
    assert item["links"] == [{"rel": "license", "href": "l"}, LINK]
    assert item["stac_extensions"] == [EXTENSION]


def test_an_item_with_no_stored_parts_loads_as_it_is():
    assert keep_stored_parts(new_item(), None) == new_item()


def test_what_the_new_item_has_is_not_replaced_or_repeated():
    item = new_item()
    item["properties"][PROPERTY] = 1.0
    item["links"].append({"rel": REL, "href": "https://example.com/new"})
    item["stac_extensions"] = [EXTENSION, "other"]
    kept = keep_stored_parts(item, STORED)
    assert kept["properties"][PROPERTY] == 1.0
    assert [lk["href"] for lk in kept["links"] if lk["rel"] == REL] == [
        "https://example.com/new"
    ]
    assert kept["stac_extensions"] == [EXTENSION, "other"]


def test_the_item_it_is_given_is_not_changed():
    item = new_item()
    keep_stored_parts(item, STORED)
    assert item == new_item()


DSN = os.environ.get("BHX_TEST_PGSTAC_DSN", "")


def served_item(conn, collection: str, item_id: str) -> dict:
    """The item as pgSTAC serves it."""
    row = conn.execute(
        "SELECT pgstac.get_item(%s, %s)", (item_id, collection)
    ).fetchone()
    assert row is not None
    return row[0]


@pytest.mark.skipif(not DSN, reason="BHX_TEST_PGSTAC_DSN names no test pgSTAC")
def test_a_reloaded_item_keeps_only_the_parts_it_is_asked_to_keep():
    url = urlparse(DSN)
    manager = DatabaseManager(
        DatabaseSchema(
            host=url.hostname or "localhost",
            port=url.port or 5432,
            user=url.username or "postgres",
            password=url.password or "",
            database=url.path.lstrip("/"),
        )
    )
    with psycopg.connect(DSN, autocommit=True) as conn:
        collection, item_id = conn.execute(
            "SELECT collection, id FROM pgstac.items ORDER BY id LIMIT 1"
        ).fetchone()
        original = served_item(conn, collection, item_id)
        marked = copy.deepcopy(original)
        marked["properties"][PROPERTY] = 7.5
        marked["links"].append(LINK)
        marked["stac_extensions"] = [*marked.get("stac_extensions", []), EXTENSION]
        try:
            manager.upsert_items([marked], collection)
            assert served_item(conn, collection, item_id)["properties"][PROPERTY] == 7.5

            # By default nothing is kept: the stored item is replaced whole.
            manager.upsert_items([copy.deepcopy(original)], collection)
            replaced = served_item(conn, collection, item_id)
            assert PROPERTY not in replaced["properties"]
            assert REL not in [lk["rel"] for lk in replaced["links"]]
            assert EXTENSION not in replaced.get("stac_extensions", [])

            # With the names given, the parts survive a reload.
            manager.upsert_items([marked], collection)
            manager.upsert_items(
                [copy.deepcopy(original)],
                collection,
                keep_properties=[PROPERTY],
                keep_link_rels=[REL],
                keep_extensions=[EXTENSION],
            )
            kept = served_item(conn, collection, item_id)
            assert kept["properties"][PROPERTY] == 7.5
            assert [lk["href"] for lk in kept["links"] if lk["rel"] == REL] == [
                LINK["href"]
            ]
            assert EXTENSION in kept["stac_extensions"]

            # Naming only a property keeps only that property.
            manager.upsert_items([copy.deepcopy(original)], collection)
            manager.upsert_items([marked], collection)
            manager.upsert_items(
                [copy.deepcopy(original)], collection, keep_properties=[PROPERTY]
            )
            partly = served_item(conn, collection, item_id)
            assert partly["properties"][PROPERTY] == 7.5
            assert REL not in [lk["rel"] for lk in partly["links"]]
            assert EXTENSION not in partly.get("stac_extensions", [])
        finally:
            manager.upsert_items([copy.deepcopy(original)], collection)
        assert served_item(conn, collection, item_id) == original
