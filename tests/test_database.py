"""Tests for creating and migrating the LTSS table on real databases."""

import json

import pytest
from sqlalchemy import Engine, inspect, text

from custom_components.ltss.database import (
    InvalidDatabaseURL,
    normalize_db_url,
    setup_database,
)
from custom_components.ltss.models import build_table

from .common import FLAVORS, all_flavors, is_hypertable

ONE_DAY_US = 86_400_000_000


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@h/db",
        "postgres://u:p@h/db",
        "postgresql+psycopg2://u:p@h/db",
        "postgresql+psycopg://u:p@h/db",
    ],
)
def test_normalize_db_url(url: str) -> None:
    normalized = normalize_db_url(url)
    assert normalized.drivername == "postgresql+psycopg"
    assert normalized.render_as_string(hide_password=False) == (
        "postgresql+psycopg://u:p@h/db"
    )


@pytest.mark.parametrize("url", ["", "sqlite:///ltss.db", "nonsense"])
def test_normalize_db_url_invalid(url: str) -> None:
    with pytest.raises(InvalidDatabaseURL):
        normalize_db_url(url)


@pytest.mark.database
@all_flavors
def test_create_table(
    db_url: str, db_engine: Engine, db_flavor: str, caplog: pytest.LogCaptureFixture
) -> None:
    _, has_postgis, has_timescaledb = FLAVORS[db_flavor]

    engine, with_location = setup_database(db_url, ONE_DAY_US)
    engine.dispose()

    assert "Creating LTSS table" in caplog.text
    assert with_location is has_postgis
    assert is_hypertable(db_engine) is has_timescaledb

    inspector = inspect(db_engine)
    columns = {col["name"] for col in inspector.get_columns("ltss")}
    assert columns == {"time", "entity_id", "state", "attributes"} | (
        {"location"} if has_postgis else set()
    )
    assert inspector.get_pk_constraint("ltss")["constrained_columns"] == [
        "time",
        "entity_id",
    ]
    indexes = {idx["name"] for idx in inspector.get_indexes("ltss")}
    assert {
        "ix_ltss_state",
        "ltss_attributes_idx",
        "ltss_entityid_time_composite_idx",
    } <= indexes

    if has_timescaledb:
        with db_engine.connect() as conn:
            interval = conn.scalar(
                text(
                    "SELECT extract(epoch FROM time_interval) "
                    "FROM timescaledb_information.dimensions "
                    "WHERE hypertable_name = 'ltss'"
                )
            )
        assert interval == 86_400

    # A second start finds the table and changes nothing
    caplog.clear()
    engine, with_location_again = setup_database(db_url, ONE_DAY_US)
    engine.dispose()
    assert "Creating LTSS table" not in caplog.text
    assert "Migrating" not in caplog.text
    assert with_location_again is has_postgis


@pytest.mark.database
@pytest.mark.parametrize("db_flavor", ["timescaledb"], indirect=True)
def test_existing_table_not_a_hypertable(
    db_url: str, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    with db_engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb"))
        build_table(with_location=False).metadata.create_all(conn)

    engine, _ = setup_database(db_url, ONE_DAY_US)
    engine.dispose()

    assert "is not a hypertable" in caplog.text


@pytest.mark.database
@pytest.mark.parametrize("db_flavor", ["postgres", "timescaledb"], indirect=True)
def test_migrate_legacy_schema(db_url: str, db_engine: Engine, db_flavor: str) -> None:
    """Tables created by LTSS 1.x: id column, text attributes, entity_id index."""
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE ltss ("
                " id BIGSERIAL,"
                " time TIMESTAMPTZ NOT NULL,"
                " entity_id VARCHAR(255),"
                " state VARCHAR(255),"
                " attributes TEXT,"
                " PRIMARY KEY (id, time))"
            )
        )
        conn.execute(text("CREATE INDEX ix_ltss_entity_id ON ltss (entity_id)"))
        conn.execute(text("CREATE INDEX ix_ltss_state ON ltss (state)"))
        if FLAVORS[db_flavor][2]:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb"))
            conn.execute(text("SELECT create_hypertable('ltss', 'time')"))
        conn.execute(
            text(
                "INSERT INTO ltss (time, entity_id, state, attributes) "
                "VALUES (now(), 'sensor.old', '1', :attributes)"
            ),
            {"attributes": json.dumps({"unit_of_measurement": "W"})},
        )

    engine, _ = setup_database(db_url, ONE_DAY_US)
    engine.dispose()

    inspector = inspect(db_engine)
    columns = {col["name"]: col for col in inspector.get_columns("ltss")}
    assert "id" not in columns
    assert str(columns["attributes"]["type"]) == "JSONB"
    assert inspector.get_pk_constraint("ltss")["constrained_columns"] == [
        "time",
        "entity_id",
    ]
    indexes = {idx["name"] for idx in inspector.get_indexes("ltss")}
    assert "ix_ltss_entity_id" not in indexes
    assert {"ltss_attributes_idx", "ltss_entityid_time_composite_idx"} <= indexes

    with db_engine.connect() as conn:
        attributes = conn.scalar(text("SELECT attributes FROM ltss"))
    assert attributes == {"unit_of_measurement": "W"}
