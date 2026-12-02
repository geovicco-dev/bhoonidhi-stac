from collections.abc import Sequence
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from pypgstac.db import PgstacDB
from pypgstac.load import Loader, Methods
from pypgstac.migrate import Migrate

from bhoonidhi_stac.logger import get_console
from bhoonidhi_stac.schemas import DatabaseSchema

_STORED_PARTS_SQL = """
    SELECT i.id,
        COALESCE(
            (SELECT jsonb_object_agg(k, i.content->'properties'->k)
             FROM unnest(%(properties)s::text[]) AS k
             WHERE i.content->'properties' ? k),
            '{}'::jsonb),
        COALESCE(
            (SELECT jsonb_agg(l)
             FROM jsonb_array_elements(i.content->'links') AS l
             WHERE l->>'rel' = ANY(%(link_rels)s::text[])),
            '[]'::jsonb),
        COALESCE(
            (SELECT jsonb_agg(e)
             FROM jsonb_array_elements(i.content->'stac_extensions') AS e
             WHERE e #>> '{}' = ANY(%(extensions)s::text[])),
            '[]'::jsonb)
    FROM pgstac.items AS i
    WHERE i.collection = %(collection)s AND i.id = ANY(%(ids)s::text[])
"""


def stored_parts(
    cur: psycopg.Cursor,
    collection_id: str,
    ids: list[str],
    properties: Sequence[str] = (),
    link_rels: Sequence[str] = (),
    extensions: Sequence[str] = (),
) -> dict[str, dict[str, Any]]:
    """The named properties, links of the named relation types and named
    extension declarations of the stored items, by item id.

    Only items that hold at least one of them are returned.
    """
    cur.execute(
        _STORED_PARTS_SQL,
        {
            "properties": list(properties),
            "link_rels": list(link_rels),
            "extensions": list(extensions),
            "collection": collection_id,
            "ids": ids,
        },
    )
    found = {
        row[0]: {"properties": row[1], "links": row[2], "stac_extensions": row[3]}
        for row in cur.fetchall()
    }
    return {
        item_id: parts
        for item_id, parts in found.items()
        if parts["properties"] or parts["links"] or parts["stac_extensions"]
    }


def keep_stored_parts(
    item: dict[str, Any], stored: dict[str, Any] | None
) -> dict[str, Any]:
    """A new item with the parts of the stored item it lacks.

    ``stored`` is one entry of ``stored_parts``; with None the item is returned
    as it is. A property is copied when the item has none of that name, the
    links of a relation type are copied when the item has no link of that
    type, and an extension declaration is copied when the item does not list it.
    """
    if stored is None:
        return item
    properties = dict(item.get("properties", {}))
    for name, value in stored["properties"].items():
        properties.setdefault(name, value)
    links = list(item.get("links", []))
    present = {link.get("rel") for link in links}
    links += [link for link in stored["links"] if link.get("rel") not in present]
    extensions = list(item.get("stac_extensions", []))
    extensions += [e for e in stored["stac_extensions"] if e not in extensions]
    return {
        **item,
        "properties": properties,
        "links": links,
        "stac_extensions": extensions,
    }


class DatabaseManager:
    def __init__(
        self,
        params: DatabaseSchema,
        verbose: bool = True,
        extra_queryables: Sequence[dict[str, Any]] = (),
    ):
        """
        Args:
            params: Connection settings
            verbose: Kept for callers that pass it
            extra_queryables: Entries written to ``pgstac.queryables`` next to
                ``QUERYABLES`` by the schema setup, in the same form. An entry
                may carry ``collection_ids``, the collections it applies to.
        """
        self.params = params
        self.console = get_console()
        self.extra_queryables = tuple(extra_queryables)

    # Required extensions for pgSTAC
    REQUIRED_EXTENSIONS = [
        {"name": "btree_gist", "min_version": None},
        {"name": "postgis", "min_version": "3.0.0"},
    ]

    def _validate_dsn(self) -> bool:
        try:
            with psycopg.connect(self.params.dsn) as _:
                self.console.print("[green]✅ PostgreSQL connection is up![/green]")
                return True
        except Exception:
            self.console.print_exception()
            raise ValueError("Invalid DSN — could not connect to PostgreSQL.")

    def _ensure_database_exists(self):
        admin_dsn = self.params.dsn
        try:
            with psycopg.connect(admin_dsn, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT 1 FROM pg_database WHERE datname = %s",
                        (self.params.database,),
                    )
                    if cur.fetchone():
                        self.console.print(
                            f"[green]✅ Database '{self.params.database}' exists.[/green]"
                        )
                    else:
                        self.console.print(
                            f"[yellow]⚠️ Database '{self.params.database}' not found. Creating...[/yellow]"
                        )
                        cur.execute(
                            f"CREATE DATABASE {sql.Identifier(self.params.database).as_string(conn)}"
                        )
                        self.console.print(
                            f"[green]✅ Database '{self.params.database}' created successfully.[/green]"
                        )
        except Exception as e:
            self.console.print_exception()
            self.console.print(
                f"[bold red]❌ Failed to check or create database: {e}[/bold red]"
            )
            raise

    def _check_extension_availability(self, cur, extension_name: str) -> bool:
        """
        Check if extension is available on the PostgreSQL server.

        Args:
            cur: Database cursor
            extension_name: Name of extension to check

        Returns:
            True if available, False otherwise
        """
        cur.execute(
            "SELECT name, default_version FROM pg_available_extensions WHERE name = %s",
            (extension_name,),
        )
        result = cur.fetchone()

        if result:
            self.console.print(f"   ├─ {extension_name}: available (v{result[1]})")
            return True
        else:
            return False

    def _check_extension_enabled(
        self, cur, extension_name: str
    ) -> tuple[bool, str | None]:
        """
        Check if extension is enabled in current database.

        Args:
            cur: Database cursor
            extension_name: Name of extension to check

        Returns:
            Tuple of (is_enabled, version)
        """
        cur.execute(
            "SELECT extname, extversion FROM pg_extension WHERE extname = %s",
            (extension_name,),
        )
        result = cur.fetchone()

        if result:
            return True, result[1]
        else:
            return False, None

    def _create_extension(self, cur, extension_name: str) -> bool:
        """
        Create extension in current database.

        Args:
            cur: Database cursor
            extension_name: Name of extension to create

        Returns:
            True if successful, False otherwise

        Raises:
            ValueError: If insufficient permissions or other error
        """
        try:
            # Use sql.Identifier to safely handle extension name
            query = sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(
                sql.Identifier(extension_name)
            )
            cur.execute(query)

            self.console.print("   │  └─ ✅ Created successfully")
            return True

        except psycopg.errors.InsufficientPrivilege as e:
            error_msg = f"""[bold red]❌ Cannot create extension '{extension_name}' — insufficient privileges[/bold red]"""
            self.console.print(error_msg)
            raise ValueError(
                f"Insufficient privileges to create extension '{extension_name}'"
            ) from e

        except Exception as e:
            self.console.print(
                f"[bold red]❌ Failed to create extension '{extension_name}': {e}[/bold red]"
            )
            raise

    def _verify_postgis_version(self, cur) -> str | None:
        """
        Verify PostGIS installation and get version.

        Args:
            cur: Database cursor

        Returns:
            PostGIS version string or None if not available
        """
        try:
            cur.execute("SELECT PostGIS_Version()")
            version = cur.fetchone()[0]
            return version
        except Exception:
            return None

    def ensure_extensions(self) -> bool:
        """
        Ensure required PostgreSQL extensions are installed and enabled.

        Returns:
            True if all extensions are ready

        Raises:
            ValueError: If extensions unavailable or cannot be created
        """

        # Connect to target database with autocommit

        try:
            with psycopg.connect(self.params.dsn, autocommit=True) as conn:
                with conn.cursor() as cur:
                    # 1: Check availability
                    unavailable = []
                    for ext in self.REQUIRED_EXTENSIONS:
                        ext_name = ext["name"]
                        if not self._check_extension_availability(
                            cur,
                            ext_name,  # ty:ignore[invalid-argument-type]
                        ):
                            unavailable.append(ext_name)

                    if unavailable:
                        error_msg = f"""[bold red]❌ Required extensions not available on PostgreSQL server:[/bold red]{", ".join(unavailable)}"""
                        self.console.print(error_msg)
                        raise ValueError(
                            f"Extensions not available: {', '.join(unavailable)}"
                        )

                    # 2: Check which are enabled and create missing ones
                    extensions_status = []
                    for ext in self.REQUIRED_EXTENSIONS:
                        ext_name = ext["name"]
                        is_enabled, version = self._check_extension_enabled(
                            cur,
                            ext_name,  # ty:ignore[invalid-argument-type]
                        )

                        if is_enabled:
                            self.console.print(
                                f"   │  └─ ✅ Already enabled (v{version})"
                            )
                            extensions_status.append((ext_name, True, version))
                        else:
                            self.console.print("   │  └─ ⚠️  Not enabled, creating...")
                            self._create_extension(
                                cur,
                                ext_name,  # ty:ignore[invalid-argument-type]
                            )

                            # Verify it was created
                            is_enabled, version = self._check_extension_enabled(
                                cur,
                                ext_name,  # ty:ignore[invalid-argument-type]
                            )
                            extensions_status.append((ext_name, is_enabled, version))

                    # 3: Verify PostGIS
                    if any(
                        ext["name"] == "postgis" for ext in self.REQUIRED_EXTENSIONS
                    ):
                        postgis_full_version = self._verify_postgis_version(cur)
                        if postgis_full_version:
                            self.console.print(
                                f"\n✅ PostGIS verification: {postgis_full_version}"
                            )

                    # Final summary
                    self.console.print(
                        "\n[green]✅ All required extensions are ready[/green]"
                    )
                    for ext_name, enabled, version in extensions_status:
                        self.console.print(f"   └─ {ext_name}: v{version}")

                    return True

        except psycopg.OperationalError as e:
            self.console.print(
                f"[bold red]❌ Cannot connect to database '{self.params.database}'[/bold red]"
            )
            self.console.print(f"   Error: {e}")
            self.console.print(
                "\n   Ensure database was created first (call _ensure_database_exists())"
            )
            raise
        except Exception:
            self.console.print_exception()
            raise

    def ensure_pgstac_schema(self) -> bool:
        """
        Initialise or migrate pgSTAC schema using pypgstac.

        Returns:
            True if schema is ready

        Raises:
            RuntimeError: If migration fails
        """
        self.console.print(
            f"\n🔄 Initializing pgSTAC schema in '{self.params.database}'..."
        )

        try:
            # Use pypgstac's PgstacDB context manager
            with PgstacDB(dsn=self.params.dsn) as db:
                # Check current version before migration
                current_version = db.version
                if current_version:
                    self.console.print(
                        f"   ├─ Current pgSTAC version: {current_version}"
                    )
                else:
                    self.console.print("   ├─ No existing pgSTAC schema found")

                # Run migrations
                self.console.print("   ├─ Running migrations...")

                migrate = Migrate(db)
                migrate.run_migration()

                # Verify new version
                new_version = db.version
                self.console.print(
                    f"   ├─ pgSTAC version after migration: {new_version}"
                )

                # Verify core tables exist
                self._verify_pgstac_tables(db)

                # After the migration, which reinstalls pgSTAC's own version
                self._read_bbox_with_heights_as_2d(db)

                # The properties the API lists as filterable, and the indexes
                # searches on product and availability need
                self._ensure_queryables(db)
                self._ensure_search_indexes(db)

                self.console.print("\n[green]✅ pgSTAC schema is ready[/green]")

                # Enable Auto Extent
                self._enable_pgstac_auto_extent(conn=db.connect())

                return True

        except Exception as e:
            self.console.print(f"[bold red]❌ pgSTAC migration failed: {e}[/bold red]")
            self.console.print_exception()
            raise RuntimeError(f"pgSTAC migration failed: {e}") from e

    def _verify_pgstac_tables(self, db: PgstacDB) -> None:
        """
        Verify core pgSTAC tables exist.

        Args:
            db: PgstacDB connection instance
        """
        required_tables = ["collections", "items", "searches", "pgstac_settings"]

        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                    SELECT table_name 
                    FROM information_schema.tables 
                    WHERE table_schema = 'pgstac' 
                    AND table_name = ANY(%s)
                """,
                (required_tables,),
            )

            found_tables = {row[0] for row in cur.fetchall()}
            missing = set(required_tables) - found_tables

            if missing:
                raise RuntimeError(f"Missing pgSTAC tables: {missing}")

            self.console.print(
                f"   ├─ Verified tables: {', '.join(sorted(found_tables))}"
            )

    def get_pgstac_version(self) -> str | None:
        """
        Get current pgSTAC version from database.

        Returns:
            Version string or None if not installed
        """

        try:
            with PgstacDB(dsn=self.params.dsn) as db:
                return db.version
        except Exception:
            return None

    # pgSTAC turns a search bbox into a shape with bbox_geom. Its version builds
    # a 3D box from a 6-number bbox (with heights), and comparing that box with
    # a 2D scene footprint fails, so such a search returns a server error. Scene
    # footprints carry no height, so the 6-number bbox is read as the 4-number
    # box it covers on the map: west, south, east, north (elements 0, 1, 3, 4).
    # Same signature and attributes as pgSTAC 0.9.12's version.
    BBOX_GEOM_2D = """
        CREATE OR REPLACE FUNCTION pgstac.bbox_geom(_bbox jsonb)
        RETURNS geometry
        LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
        AS $function$
        SELECT CASE jsonb_array_length(_bbox)
            WHEN 4 THEN ST_SetSRID(ST_MakeEnvelope(
                (_bbox->>0)::float, (_bbox->>1)::float,
                (_bbox->>2)::float, (_bbox->>3)::float
            ), 4326)
            WHEN 6 THEN ST_SetSRID(ST_MakeEnvelope(
                (_bbox->>0)::float, (_bbox->>1)::float,
                (_bbox->>3)::float, (_bbox->>4)::float
            ), 4326)
            ELSE null END;
        $function$;
    """

    def _read_bbox_with_heights_as_2d(self, db: PgstacDB) -> None:
        """Make a 6-number search bbox (with heights) search its 2D map box.

        Runs after every migration, since a pgSTAC upgrade reinstalls its own
        ``bbox_geom``. Nothing stored depends on the function: it is called
        only for a search area, and for an item that has no geometry.
        """
        with db.connect().cursor() as cur:
            cur.execute(self.BBOX_GEOM_2D)
        self.console.print("   ├─ Search bbox with heights read as its 2D box")

    # The scene properties the STAC API lists at /queryables, so a client can
    # see what it may filter on, each property's type and what it means. The
    # wrappers are the ones pgSTAC's own search applies to these values: gsd
    # is stored as a number, the other two as text.
    #
    # No entry names an index type. pgSTAC would then build an index on the
    # property alone, and drop any other index on that property when it next
    # maintains its tables; the indexes searches need are built below.
    QUERYABLES: tuple[dict[str, Any], ...] = (
        {
            "name": "gsd",
            "definition": {
                "title": "Resolution",
                "description": (
                    "The sensor's resolution in metres, from the portal's product list"
                ),
                "type": "number",
            },
            "property_wrapper": "to_float",
            "property_index_type": None,
        },
        {
            "name": "SELECTION",
            "definition": {
                "title": "Product",
                "description": (
                    "The portal's product name: satellite, sensor and product "
                    "joined by underscores, such as Sentinel-2B_MSI_Level-2A, "
                    "or satellite and sensor only, such as Aqua_MODIS, for a "
                    "sensor's default product"
                ),
                "type": "string",
            },
            "property_wrapper": "to_text",
            "property_index_type": None,
        },
        {
            "name": "bhoonidhi:availability",
            "definition": {
                "title": "Availability",
                "description": (
                    "How the scene could be obtained when it was last searched: "
                    "direct_available (open data, staged for download), "
                    "direct_unavailable (open data, not currently staged; a "
                    "download may fail until it is requested on the portal), "
                    "on_order (must be ordered on the portal), priced (requires "
                    "payment)"
                ),
                "type": "string",
                "enum": [
                    "direct_available",
                    "direct_unavailable",
                    "on_order",
                    "priced",
                ],
            },
            "property_wrapper": "to_text",
            "property_index_type": None,
        },
    )

    # The properties that get an index on every scene table, and the short
    # name each index carries. A search returns the newest scenes first, so
    # the index holds the property and then the date, newest first: a table
    # can then hand over its newest matching scenes directly, and a table
    # with no match answers at once. Without it, a filter on either property
    # across every collection with no area reads each table to its end (a
    # product no scene has took 88 s on 8 million scenes). An index on the
    # property alone was tried and helped only pages of 250 scenes or more.
    #
    # Resolution gets none: all scenes of a sensor share one or two
    # resolutions, so leaving out the collections that cannot match is what
    # makes a resolution filter fast.
    SEARCH_INDEXES: tuple[tuple[str, str], ...] = (
        ("SELECTION", "selection"),
        ("bhoonidhi:availability", "availability"),
    )

    def _ensure_queryables(self, db: PgstacDB) -> None:
        """Write the entries in ``QUERYABLES`` and ``extra_queryables`` that are
        missing or differ.

        Nothing is written when every entry already matches. An entry without
        ``collection_ids`` applies to every collection; an entry with them
        names only the collections already registered, and waits for a later
        run while none is. The entries name no index type, so pgSTAC builds
        and drops nothing for them.
        """
        conn = db.connect()
        wanted_entries = (*self.QUERYABLES, *self.extra_queryables)
        names = [q["name"] for q in wanted_entries]
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT name, definition, property_wrapper, property_index_type,
                    collection_ids
                FROM pgstac.queryables
                WHERE name = ANY(%s)
                """,
                (names,),
            )
            existing = {row[0]: row[1:] for row in cur.fetchall()}
            cur.execute("SELECT id FROM pgstac.collections")
            registered = {row[0] for row in cur.fetchall()}

        entries = []
        for q in wanted_entries:
            ids = q.get("collection_ids")
            if ids is not None:
                ids = [c for c in ids if c in registered]
                if not ids:
                    self.console.print(
                        f"   ├─ Queryable {q['name']} waits for its collections"
                    )
                    continue
            entries.append({**q, "collection_ids": ids})

        def wanted(q: dict[str, Any]) -> tuple:
            return (
                q["definition"],
                q["property_wrapper"],
                q["property_index_type"],
                q["collection_ids"],
            )

        changed = [q for q in entries if existing.get(q["name"]) != wanted(q)]
        if not changed:
            self.console.print("   ├─ Queryables up to date")
            return

        with conn.transaction(), conn.cursor() as cur:
            for q in changed:
                values = (
                    Jsonb(q["definition"]),
                    q["property_wrapper"],
                    q["property_index_type"],
                    q["collection_ids"],
                    q["name"],
                )
                if q["name"] in existing:
                    cur.execute(
                        """
                        UPDATE pgstac.queryables
                        SET definition = %s, property_wrapper = %s,
                            property_index_type = %s, collection_ids = %s
                        WHERE name = %s
                        """,
                        values,
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO pgstac.queryables
                            (definition, property_wrapper, property_index_type,
                             collection_ids, name)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        values,
                    )
        self.console.print(
            f"   ├─ Queryables written: {', '.join(q['name'] for q in changed)}"
        )

    def _ensure_search_indexes(self, db: PgstacDB) -> None:
        """Build the ``SEARCH_INDEXES`` indexes on every scene table that lacks
        them, then refresh those tables' statistics.

        The indexes on all tables are built in one transaction, so a failure
        leaves none half done. While they build, writes to the scene tables
        wait; searches do not. A table that already has them is skipped, so a
        re-run builds nothing. A collection's table created after this run
        gets them the next time it runs.
        """
        conn = db.connect()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.relname
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'pgstac' AND c.relkind = 'r'
                  AND c.relispartition AND c.relname LIKE '\\_items\\_%%'
                """
            )
            tables = sorted(row[0] for row in cur.fetchall())
            cur.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'pgstac'")
            present = {row[0] for row in cur.fetchall()}

        wanted = [
            (table, prop, f"{table}_{tag}_datetime_idx")
            for table in tables
            for prop, tag in self.SEARCH_INDEXES
        ]
        missing = [w for w in wanted if w[2] not in present]
        if not missing:
            self.console.print(
                f"   ├─ Search indexes present on all {len(tables)} scene tables"
            )
            return

        with conn.transaction(), conn.cursor() as cur:
            for table, prop, index in missing:
                cur.execute(
                    sql.SQL(
                        "CREATE INDEX IF NOT EXISTS {index} ON pgstac.{table} "
                        "(to_text((content -> 'properties') -> {prop}), datetime DESC)"
                    ).format(
                        index=sql.Identifier(index),
                        table=sql.Identifier(table),
                        prop=sql.Literal(prop),
                    )
                )
        built = sorted({table for table, _, _ in missing})
        self.console.print(
            f"   ├─ Search indexes built: {len(missing)} on {len(built)} scene tables"
        )

        # The planner chooses a new index only once the table's statistics
        # cover it, so refresh them (ANALYZE samples each table; it does not
        # read every scene).
        with conn.cursor() as cur:
            for table in built:
                cur.execute(
                    sql.SQL("ANALYZE pgstac.{table}").format(
                        table=sql.Identifier(table)
                    )
                )
        self.console.print(f"   ├─ Statistics refreshed on {len(built)} scene tables")

    def _enable_pgstac_auto_extent(self, conn):
        """Sets the PgSTAC setting to automatically update collection extents."""
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO pgstac.pgstac_settings (name, value)
                    VALUES ('update_collection_extent', 'true')
                    ON CONFLICT (name) DO UPDATE SET value = 'true';
                """
                )
            self.console.print(
                "[green]✅ pgSTAC automatic extent update enabled.[/green]"
            )
        except Exception:
            self.console.print_exception()

    def register_collection(self, collection: dict[str, Any]) -> str:
        """
        Register a STAC collection in pgSTAC.

        Args:
            collection: STAC Collection dict with required fields:
                - id: Unique collection identifier
                - type: "Collection"
                - stac_version: "1.0.0"
                - description: Collection description
                - license: License identifier
                - extent: Spatial and temporal extent
                - links: List of link objects

        Returns:
            Collection ID

        Raises:
            ValueError: If collection is invalid
            RuntimeError: If registration fails
        """
        # Validate minimum required fields
        required_fields = ["id", "type", "description", "license", "extent", "links"]
        missing = [f for f in required_fields if f not in collection]
        if missing:
            raise ValueError(f"Collection missing required fields: {missing}")

        if collection.get("type") != "Collection":
            raise ValueError("Collection 'type' must be 'Collection'")

        # Ensure stac_version is set
        if "stac_version" not in collection:
            collection["stac_version"] = "1.0.0"

        collection_id = collection["id"]

        self.console.print(f"\n📦 Registering collection '{collection_id}'...")

        try:
            with PgstacDB(dsn=self.params.dsn) as db:
                loader = Loader(db=db)

                # Check if collection exists
                existing = self._get_collection(db, collection_id)

                if existing:
                    self.console.print("   ├─ Collection exists, updating...")
                    # Use upsert to update
                    loader.load_collections(
                        file=self._dict_to_ndjson_iter([collection]),
                        insert_mode=Methods.upsert,
                    )
                else:
                    self.console.print("   ├─ Creating new collection...")
                    loader.load_collections(
                        file=self._dict_to_ndjson_iter([collection]),
                        insert_mode=Methods.insert,
                    )

                # The extent follows the scenes, as pgSTAC's automatic update
                # sets it whenever scenes are saved. A collection that gets
                # no new scenes would otherwise keep the registered extent.
                if self._set_extent_from_scenes(db, collection_id):
                    self.console.print("   ├─ Extent set from its scenes")
                else:
                    self.console.print("   ├─ No scenes yet, registered extent kept")

                self.console.print(
                    f"[green]   └─ ✅ Collection '{collection_id}' registered[/green]"
                )

                return collection_id

        except Exception as e:
            self.console.print(
                f"[bold red]❌ Failed to register collection: {e}[/bold red]"
            )
            self.console.print_exception()
            raise RuntimeError(f"Collection registration failed: {e}") from e

    def _set_extent_from_scenes(self, db: PgstacDB, collection_id: str) -> bool:
        """
        Set a collection's extent (dates and box) from the scenes it holds.

        Uses pgSTAC's ``collection_extent``, which reads the per-partition
        summary, the same value its automatic update writes: the first to
        the newest scene date, and the box around every footprint.

        Args:
            db: PgstacDB connection
            collection_id: Collection identifier

        Returns:
            True if the extent was set, False if the collection holds no
            scenes (its registered extent stays)
        """
        updated = db.query_one(
            """
            UPDATE pgstac.collections
            SET content = jsonb_set(content, '{extent}', e.extent)
            FROM (SELECT pgstac.collection_extent(%s, FALSE) AS extent) AS e
            WHERE id = %s AND e.extent IS NOT NULL
            RETURNING id
            """,
            [collection_id, collection_id],
        )
        return updated is not None

    def _get_collection(self, db: PgstacDB, collection_id: str) -> dict | None:
        """
        Get collection by ID from pgSTAC.

        Args:
            db: PgstacDB connection
            collection_id: Collection identifier

        Returns:
            Collection dict or None if not found
        """
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT content FROM pgstac.collections WHERE id = %s",
                (collection_id,),
            )
            result = cur.fetchone()
            return result[0] if result else None

    def _dict_to_ndjson_iter(self, items: list[dict]):
        """
        Convert list of dicts to newline-delimited JSON iterator.

        pypgstac's loader expects an iterable of JSON strings.

        Args:
            items: List of dictionaries

        Yields:
            JSON string for each item
        """
        import json

        for item in items:
            yield json.dumps(item)

    def upsert_items(
        self,
        items: list[dict[str, Any]],
        collection_id: str,
        method: str = "upsert",
        keep_properties: Sequence[str] = (),
        keep_link_rels: Sequence[str] = (),
        keep_extensions: Sequence[str] = (),
    ) -> dict[str, int]:
        """
        Insert or update STAC items in pgSTAC.

        Args:
            items: List of STAC Item dicts (or portal result dicts to transform)
            collection_id: Target collection ID
            method: Insert method - 'insert', 'insert_ignore', or 'upsert'
            keep_properties: Names of properties to copy from the stored item
                into the item that replaces it, when the new item lacks them
            keep_link_rels: Relation types of links to copy from the stored
                item, when the new item has no link of that type
            keep_extensions: Extension declarations (``stac_extensions``
                URLs) to copy from the stored item, when the new item lacks
                them. By default nothing is kept: a stored item is replaced
                whole.

        Returns:
            Dict with counts: {'inserted': n, 'updated': n, 'errors': n}

        Raises:
            RuntimeError: If bulk insert fails
        """
        if not items:
            return {"inserted": 0, "updated": 0, "errors": 0}

        # Map method string to pypgstac Methods enum
        method_map = {
            "insert": Methods.insert,
            "insert_ignore": Methods.ignore,
            "upsert": Methods.upsert,
        }

        if method not in method_map:
            raise ValueError(
                f"Invalid method '{method}'. Use: {list(method_map.keys())}"
            )

        self.console.print(
            f"\n📥 Loading {len(items)} items into collection '{collection_id}'..."
        )
        self.console.print(f"   ├─ Method: {method}")

        try:
            with PgstacDB(dsn=self.params.dsn) as db:
                loader = Loader(db=db)

                # Transform portal dicts to STAC items if needed
                stac_items = [
                    self._ensure_stac_item(item, collection_id) for item in items
                ]

                # Filter out any None results (failed transformations)
                valid_items = [i for i in stac_items if i is not None]
                error_count = len(stac_items) - len(valid_items)
                if valid_items and (
                    keep_properties or keep_link_rels or keep_extensions
                ):
                    valid_items = self._keep_stored_parts(
                        valid_items,
                        collection_id,
                        keep_properties,
                        keep_link_rels,
                        keep_extensions,
                    )

                if valid_items:
                    loader.load_items(
                        file=self._dict_to_ndjson_iter(valid_items),
                        insert_mode=method_map[method],
                    )

                result = {
                    "inserted": len(valid_items) if method != "upsert" else 0,
                    "updated": len(valid_items) if method == "upsert" else 0,
                    "errors": error_count,
                }

                self.console.print(
                    f"[green]   └─ ✅ Loaded {len(valid_items)} items[/green]"
                )
                if error_count:
                    self.console.print(
                        f"[yellow]      ⚠️ {error_count} items failed transformation[/yellow]"
                    )

                return result

        except Exception as e:
            self.console.print(f"[bold red]❌ Failed to load items: {e}[/bold red]")
            self.console.print_exception()
            raise RuntimeError(f"Item loading failed: {e}") from e

    def _keep_stored_parts(
        self,
        items: list[dict[str, Any]],
        collection_id: str,
        properties: Sequence[str],
        link_rels: Sequence[str],
        extensions: Sequence[str],
    ) -> list[dict[str, Any]]:
        """The items with the named parts of the stored items they replace."""
        ids = [item["id"] for item in items]
        with psycopg.connect(self.params.dsn) as conn, conn.cursor() as cur:
            stored = stored_parts(
                cur, collection_id, ids, properties, link_rels, extensions
            )
        return [keep_stored_parts(item, stored.get(item["id"])) for item in items]

    def _ensure_stac_item(self, item: dict, collection_id: str) -> dict | None:
        """
        Ensure item is valid STAC Item format, transforming if needed.

        If item is already STAC format (has 'type': 'Feature'), pass through.
        If item is portal format (has 'SATELLITE', 'DOP', etc.), transform.

        Args:
            item: Item dict (either STAC or portal format)
            collection_id: Collection to assign

        Returns:
            STAC Item dict or None if transformation fails
        """
        # Already a STAC item?
        if item.get("type") == "Feature" and "geometry" in item:
            # Ensure collection is set
            item["collection"] = collection_id
            return item

        # Transform portal format to STAC
        try:
            return self._transform_bhoonidhi_scene_to_stac(item, collection_id)
        except Exception as e:
            self.console.print(
                f"[yellow]   ⚠️ Transform failed for {item.get('ID', 'unknown')}: {e}[/yellow]"
            )
            return None

    def _transform_bhoonidhi_scene_to_stac(
        self, scene_meta: dict, collection_id: str
    ) -> dict:
        """Transform a Bhoonidhi portal scene dict into a STAC Item.

        Uses the bhoonidhi-downloader's URL builders and classifiers
        to produce correct quicklook/metadata URLs and rich properties.
        """
        from datetime import datetime

        from bhoonidhi_downloader.core.search.availability import (
            access_of,
            availability_of,
            is_downloadable,
        )
        from bhoonidhi_downloader.core.search.utils import (
            get_quicklook_url,
            get_scene_meta_url,
            scene_resolution,
        )

        # ── coordinates ──────────────────────────────────────────

        def to_float(val):
            try:
                return float(val)
            except (TypeError, ValueError):
                return 0.0

        nw_lat = to_float(scene_meta.get("ImgCrnNWLat") or scene_meta.get("CrnNWLat"))
        nw_lon = to_float(scene_meta.get("ImgCrnNWLon") or scene_meta.get("CrnNWLon"))
        ne_lat = to_float(scene_meta.get("ImgCrnNELat") or scene_meta.get("CrnNELat"))
        ne_lon = to_float(scene_meta.get("ImgCrnNELon") or scene_meta.get("CrnNELon"))
        se_lat = to_float(scene_meta.get("ImgCrnSELat") or scene_meta.get("CrnSELat"))
        se_lon = to_float(scene_meta.get("ImgCrnSELon") or scene_meta.get("CrnSELon"))
        sw_lat = to_float(scene_meta.get("ImgCrnSWLat") or scene_meta.get("CrnSWLat"))
        sw_lon = to_float(scene_meta.get("ImgCrnSWLon") or scene_meta.get("CrnSWLon"))

        geometry = {
            "type": "Polygon",
            "coordinates": [
                [
                    [nw_lon, nw_lat],
                    [ne_lon, ne_lat],
                    [se_lon, se_lat],
                    [sw_lon, sw_lat],
                    [nw_lon, nw_lat],
                ]
            ],
        }

        lons = [nw_lon, ne_lon, se_lon, sw_lon]
        lats = [nw_lat, ne_lat, se_lat, sw_lat]
        bbox = [min(lons), min(lats), max(lons), max(lats)]

        # ── datetime ─────────────────────────────────────────────

        dop_str = scene_meta.get("DOP", "")
        try:
            dop = datetime.strptime(dop_str, "%d-%b-%Y")  # noqa: DTZ007
            datetime_str = dop.strftime("%Y-%m-%dT00:00:00Z")
        except ValueError:
            datetime_str = datetime.utcnow().strftime("%Y-%m-%dT00:00:00Z")  # noqa: DTZ003

        # ── access / availability (SDK classifiers) ──────────────

        access = access_of(scene_meta)
        availability = availability_of(scene_meta)
        downloadable = is_downloadable(scene_meta)

        # ── resolution (looked up from archive manifest) ─────────

        gsd_str = scene_resolution(scene_meta)
        gsd = None
        if gsd_str and gsd_str != "-":
            try:
                gsd = float(gsd_str)
            except (ValueError, TypeError):
                pass

        # ── STAC-standard properties alongside raw portal fields ─
        # Portal fields whose meaning differs from a STAC extension field stay
        # as raw fields only. PATHNO numbers ground tracks by their position
        # on the ground, while the sat extension's relative orbit counts
        # orbits in the order they are flown. PASS_TYPE holds the portal's
        # own codes (SSR, PLD, X, D, N and others), not ascending or
        # descending, and ROLL is a signed roll angle, not an azimuth.

        properties = {
            # preserve all raw portal fields
            **scene_meta,
            # STAC core
            "datetime": datetime_str,
            "platform": str(scene_meta.get("SATELLITE", "")).lower(),
            "instruments": [str(scene_meta.get("SENSOR", ""))],
            # STAC extensions
            "gsd": gsd,
            # bhoonidhi extensions
            "bhoonidhi:access": access.value,
            "bhoonidhi:availability": availability.value,
            "bhoonidhi:downloadable": downloadable,
            "bhoonidhi:product_type": scene_meta.get("PRODTYPE"),
            "bhoonidhi:product_code": scene_meta.get("PRODCODE"),
            "bhoonidhi:selection": scene_meta.get("SELECTION"),
            "bhoonidhi:quality_score": scene_meta.get("QUALITY_SCORE"),
            "bhoonidhi:downloaded": False,
            "bhoonidhi:status": "L0",
            "bhoonidhi:cloud_cover": None,
        }

        # ── assets (SDK URL builders) ────────────────────────────

        assets = {}

        quicklook_url = get_quicklook_url(scene_meta)
        if quicklook_url:
            # extension depends on TABLETYPE (SMETA -> .jpeg, PMETA -> .jpg)
            ext = quicklook_url.rsplit(".", 1)[-1] if "." in quicklook_url else "jpg"
            assets["thumbnail"] = {
                "href": quicklook_url,
                "type": f"image/{ext}",
                "roles": ["thumbnail"],
            }

        metadata_url = get_scene_meta_url(scene_meta)
        if metadata_url:
            # only present for open-data + PMETA scenes; handles
            # Sentinel-1/2, Novasar, NISAR naming quirks
            assets["metadata"] = {
                "href": metadata_url,
                "type": "application/xml",
                "roles": ["metadata"],
            }

        # ── assemble ─────────────────────────────────────────────

        return {
            "type": "Feature",
            "stac_version": "1.0.0",
            "stac_extensions": [],
            "id": scene_meta.get("ID") or scene_meta.get("FILENAME"),
            "geometry": geometry,
            "bbox": bbox,
            "datetime": datetime_str,
            "collection": collection_id,
            "properties": properties,
            "links": [],
            "assets": assets,
        }

    def get_collection_item_count(self, collection_id: str) -> int:
        """
        Get count of items in a collection.

        Args:
            collection_id: Collection identifier

        Returns:
            Number of items
        """

        with PgstacDB(dsn=self.params.dsn) as db, db.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM pgstac.items WHERE collection = %s",
                    (collection_id,),
                )
                return cur.fetchone()[0]

    def delete_collection(self, collection_id: str, cascade_items: bool = True) -> None:
        """
        Delete a STAC collection and optionally all its items from pgSTAC.

        Args:
            collection_id: ID of the collection to delete.
            cascade_items: If True, delete all items in this collection first.

        Raises:
            RuntimeError: If deletion fails.
        """
        self.console.print(f"\n[red]🗑 Deleting collection '{collection_id}'[/red]")

        try:
            with PgstacDB(dsn=self.params.dsn) as db:
                with db.connect() as conn:
                    with conn.cursor() as cur:
                        # 1. Optionally delete items first
                        if cascade_items:
                            self.console.print(
                                f"   ├─ Deleting items for collection '{collection_id}'..."
                            )
                            cur.execute(
                                "DELETE FROM pgstac.items WHERE collection = %s",
                                (collection_id,),
                            )
                            deleted_items = cur.rowcount
                            self.console.print(
                                f"   │  └─ Removed {deleted_items} item(s)"
                            )

                        # 2. Delete the collection row itself
                        self.console.print(
                            f"   ├─ Deleting collection metadata for '{collection_id}'..."
                        )
                        cur.execute(
                            "DELETE FROM pgstac.collections WHERE id = %s",
                            (collection_id,),
                        )
                        deleted_collections = cur.rowcount

                        if deleted_collections == 0:
                            self.console.print(
                                f"[yellow]   │  └─ No collection with id '{collection_id}' found[/yellow]"
                            )
                        else:
                            self.console.print(
                                f"[green]   │  └─ Collection '{collection_id}' deleted[/green]"
                            )

                    conn.commit()

        except Exception as e:
            self.console.print(
                f"[bold red]❌ Failed to delete collection '{collection_id}': {e}[/bold red]"
            )
            self.console.print_exception()
            raise RuntimeError(
                f"Collection deletion failed for '{collection_id}': {e}"
            ) from e
