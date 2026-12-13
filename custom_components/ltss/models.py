"""Database schema and row conversion for LTSS."""

from datetime import datetime
import logging
from typing import Any, NotRequired, TypedDict

from geoalchemy2 import Geometry
from sqlalchemy import Column, DateTime, Index, MetaData, String, Table
from sqlalchemy.dialects.postgresql import JSONB

from homeassistant.const import ATTR_LATITUDE, ATTR_LONGITUDE
from homeassistant.core import State
from homeassistant.helpers.json import json_bytes
import homeassistant.util.dt as dt_util
from homeassistant.util.json import json_loads

from .const import TABLE_NAME

_LOGGER = logging.getLogger(__name__)

ATTRIBUTES_INDEX = "ltss_attributes_idx"
ENTITY_ID_TIME_INDEX = "ltss_entityid_time_composite_idx"

NUL_ESCAPE = b"\\u0000"


class LTSSRow(TypedDict):
    """A row of the LTSS table, ready to be inserted."""

    time: datetime
    entity_id: str
    state: str
    attributes: bytes
    location: NotRequired[str | None]


def build_table(*, with_location: bool) -> Table:
    """Build the LTSS table definition.

    The location column (PostGIS) only exists when PostGIS was available at the
    time the table was created, so the definition is built to match the database.
    """
    columns = [
        Column("time", DateTime(timezone=True), primary_key=True),
        Column("entity_id", String(255), primary_key=True),
        Column("state", String(255), index=True),
        Column("attributes", JSONB),
    ]
    if with_location:
        columns.append(Column("location", Geometry("POINT", srid=4326)))

    table = Table(TABLE_NAME, MetaData(), *columns)
    Index(ATTRIBUTES_INDEX, table.c.attributes, postgresql_using="gin")
    Index(ENTITY_ID_TIME_INDEX, table.c.entity_id, table.c.time.desc())
    return table


def get_index(table: Table, name: str) -> Index:
    """Return the index with the given name from a table definition."""
    return next(index for index in table.indexes if index.name == name)


def _replace_nul(obj: Any) -> Any:
    """Replace NUL characters in all strings, like LTSS does for the state."""
    if isinstance(obj, str):
        return obj.replace("\x00", "\ufffd")
    if isinstance(obj, dict):
        return {_replace_nul(key): _replace_nul(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_replace_nul(value) for value in obj]
    return obj


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def build_row(
    entity_id: str, time_fired: float, state: State, *, with_location: bool
) -> LTSSRow | None:
    """Convert a state into a row, or return None if it cannot be stored."""
    attributes = dict(state.attributes)
    location: str | None = None
    if with_location:
        lat = attributes.pop(ATTR_LATITUDE, None)
        lon = attributes.pop(ATTR_LONGITUDE, None)
        if _is_number(lat) and _is_number(lon):
            location = f"SRID=4326;POINT({lon} {lat})"

    try:
        # Serialized here (not by SQLAlchemy) so that one bad state cannot fail a
        # whole batch
        serialized = json_bytes(attributes)
    except TypeError, ValueError:
        _LOGGER.warning("State attributes are not JSON serializable: %s", state)
        return None
    if NUL_ESCAPE in serialized:
        # PostgreSQL rejects NUL characters in JSONB. Rare, so only then pay for a
        # round trip; it also reaches strings produced by the JSON encoder.
        serialized = json_bytes(_replace_nul(json_loads(serialized)))

    row = LTSSRow(
        time=dt_util.utc_from_timestamp(time_fired),
        entity_id=entity_id,
        state=state.state.replace("\x00", "\ufffd"),
        attributes=serialized,
    )
    if with_location:
        row["location"] = location
    return row
