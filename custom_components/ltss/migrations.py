"""Schema migrations for tables created by older versions of LTSS."""

import logging

from sqlalchemy import Engine, Text, inspect, text

from .const import TABLE_NAME
from .models import ATTRIBUTES_INDEX, ENTITY_ID_TIME_INDEX, build_table, get_index

_LOGGER = logging.getLogger(__name__)

LEGACY_ENTITY_ID_INDEX = "ix_ltss_entity_id"


def check_and_migrate(engine: Engine) -> None:
    """Migrate the LTSS table to the latest schema, if required."""
    inspector = inspect(engine)
    columns = {col["name"]: col for col in inspector.get_columns(TABLE_NAME)}
    indexes = {idx["name"] for idx in inspector.get_indexes(TABLE_NAME)}
    table = build_table(with_location="location" in columns)

    # Attributes column Text -> JSONB
    if isinstance(columns["attributes"]["type"], Text):
        _LOGGER.warning(
            "Migrating the attributes column to JSONB, this might take a couple of minutes!"
        )
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"ALTER TABLE {TABLE_NAME} "
                    "ALTER COLUMN attributes TYPE JSONB USING attributes::JSONB"
                )
            )
        _LOGGER.info("Migration completed successfully!")

    if ATTRIBUTES_INDEX not in indexes:
        _LOGGER.warning(
            "Creating an index for the attributes column, this might take a couple of minutes!"
        )
        get_index(table, ATTRIBUTES_INDEX).create(bind=engine)
        _LOGGER.info("Index created successfully!")

    if ENTITY_ID_TIME_INDEX not in indexes:
        _LOGGER.warning(
            "Creating a composite index over entity_id and time columns, "
            "this might take a couple of minutes!"
        )
        get_index(table, ENTITY_ID_TIME_INDEX).create(bind=engine)
        _LOGGER.info("Index created successfully!")

        if LEGACY_ENTITY_ID_INDEX in indexes:
            _LOGGER.warning("Index on entity_id no longer needed, dropping...")
            with engine.begin() as conn:
                conn.execute(text(f"DROP INDEX {LEGACY_ENTITY_ID_INDEX}"))

    if "id" in columns:
        _LOGGER.warning(
            "Removing the id column and changing the primary key to (time, entity_id), "
            "this might take a couple of minutes!"
        )
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"ALTER TABLE {TABLE_NAME} "
                    f"DROP CONSTRAINT IF EXISTS {TABLE_NAME}_pkey CASCADE, "
                    "ADD PRIMARY KEY (time, entity_id)"
                )
            )
            conn.execute(text(f"ALTER TABLE {TABLE_NAME} DROP COLUMN id"))
        _LOGGER.info("Migration completed successfully!")
