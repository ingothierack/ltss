"""Database connection and schema management for LTSS."""

import logging
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from homeassistant.helpers.json import json_dumps

from .const import TABLE_NAME
from .migrations import check_and_migrate
from .models import build_table

_LOGGER = logging.getLogger(__name__)

DRIVER = "postgresql+psycopg"
CONNECT_TIMEOUT = 10


class InvalidDatabaseURL(ValueError):
    """The database URL is malformed or does not point to PostgreSQL."""


def normalize_db_url(db_url: str) -> URL:
    """Parse a database URL and force the psycopg (v3) driver.

    Accepts `postgresql://`, `postgres://` and any `postgresql+<driver>://` URL so
    existing configurations (written for psycopg2) keep working.
    """
    try:
        url = make_url(db_url)
    except ArgumentError as err:
        raise InvalidDatabaseURL(str(err)) from err
    if url.get_backend_name() not in ("postgresql", "postgres"):
        raise InvalidDatabaseURL(f"Not a PostgreSQL URL: {url.get_backend_name()}")
    return url.set(drivername=DRIVER)


def _json_serializer(obj: Any) -> bytes | str:
    # Attributes are serialized by the writer thread, see models.build_row
    if isinstance(obj, bytes):
        return obj
    return json_dumps(obj)


def create_db_engine(db_url: str) -> Engine:
    """Create an engine for the given database URL."""
    url = normalize_db_url(db_url)
    connect_args = (
        {} if "connect_timeout" in url.query else {"connect_timeout": CONNECT_TIMEOUT}
    )
    return create_engine(
        url,
        json_serializer=_json_serializer,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


def validate_connection(db_url: str) -> None:
    """Connect to the database once, raising on failure."""
    engine = create_db_engine(db_url)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    finally:
        engine.dispose()


def setup_database(db_url: str, chunk_time_interval: int) -> tuple[Engine, bool]:
    """Connect, create or migrate the LTSS table.

    Returns the engine and whether the table has a location (PostGIS) column.
    """
    engine = create_db_engine(db_url)
    try:
        # DDL and extension management run outside of transactions
        autocommit = engine.execution_options(isolation_level="AUTOCOMMIT")
        with autocommit.connect() as conn:
            if not inspect(conn).has_table(TABLE_NAME):
                _create_table(conn, _available_extensions(conn))

        check_and_migrate(engine)

        with autocommit.connect() as conn:
            if "timescaledb" in _installed_extensions(conn):
                _set_chunk_time_interval(conn, chunk_time_interval)
            columns = {col["name"] for col in inspect(conn).get_columns(TABLE_NAME)}
    except BaseException:
        engine.dispose()
        raise

    return engine, "location" in columns


def _available_extensions(conn: Connection) -> set[str]:
    return set(
        conn.scalars(
            text(
                "SELECT name FROM pg_available_extensions "
                "WHERE name IN ('postgis', 'timescaledb')"
            )
        )
    )


def _installed_extensions(conn: Connection) -> set[str]:
    return set(conn.scalars(text("SELECT extname FROM pg_extension")))


def _create_table(conn: Connection, extensions: set[str]) -> None:
    _LOGGER.info("Creating LTSS table")

    with_location = "postgis" in extensions
    if with_location:
        _LOGGER.info(
            "PostGIS extension is available, activating location extraction..."
        )
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis CASCADE"))

    build_table(with_location=with_location).metadata.create_all(conn)

    if "timescaledb" in extensions:
        _LOGGER.info("TimescaleDB extension is available, creating hypertable...")
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE"))
        conn.execute(
            text(
                f"SELECT create_hypertable('{TABLE_NAME}', 'time', if_not_exists => TRUE)"
            )
        )


def _set_chunk_time_interval(conn: Connection, chunk_time_interval: int) -> None:
    # The chunk time interval can be adjusted at any time, it applies to new chunks
    is_hypertable = conn.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM timescaledb_information.hypertables "
            "WHERE hypertable_name = :name)"
        ),
        {"name": TABLE_NAME},
    )
    if not is_hypertable:
        _LOGGER.warning(
            "TimescaleDB is installed but the LTSS table is not a hypertable, "
            "chunk_time_interval is ignored"
        )
        return
    conn.execute(
        text(
            f"SELECT set_chunk_time_interval('{TABLE_NAME}', {int(chunk_time_interval)})"
        )
    )
