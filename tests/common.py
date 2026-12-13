"""Shared helpers for LTSS tests."""

from typing import Any

import pytest
from sqlalchemy import Engine, text

# flavor -> (image, has PostGIS, has TimescaleDB)
FLAVORS: dict[str, tuple[str, bool, bool]] = {
    "postgres": ("postgres:18-alpine", False, False),
    "postgis": ("postgis/postgis:18-3.7-alpine", True, False),
    "timescaledb": ("timescale/timescaledb:latest-pg18", False, True),
    "timescaledb-ha": ("timescale/timescaledb-ha:pg18", True, True),
}

all_flavors = pytest.mark.parametrize("db_flavor", list(FLAVORS), indirect=True)


def fetch_rows(engine: Engine) -> list[dict[str, Any]]:
    """Return all LTSS rows, location as text when present."""
    with engine.connect() as conn:
        columns = set(
            conn.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'ltss'"
                )
            )
        )
        location = ", ST_AsText(location) AS location" if "location" in columns else ""
        result = conn.execute(
            text(
                f"SELECT time, entity_id, state, attributes{location} "
                "FROM ltss ORDER BY time, entity_id"
            )
        )
        return [dict(row._mapping) for row in result]


def is_hypertable(engine: Engine) -> bool:
    """Return whether the LTSS table is a TimescaleDB hypertable."""
    with engine.connect() as conn:
        if not conn.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'timescaledb')"
            )
        ):
            return False
        return bool(
            conn.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = 'ltss')"
                )
            )
        )
