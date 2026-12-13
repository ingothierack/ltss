"""Tests for the batching writer thread."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
import logging
import time
from unittest.mock import patch

import pytest
from sqlalchemy import Engine, create_engine, text

from custom_components.ltss.database import (
    create_db_engine,
    normalize_db_url,
    setup_database,
)
from custom_components.ltss.models import LTSSRow
from custom_components.ltss.writer import LTSSWriter
from homeassistant.core import State

from .common import fetch_rows

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _row(entity_id: str, offset: int = 0) -> LTSSRow:
    return LTSSRow(
        time=T0 + timedelta(seconds=offset),
        entity_id=entity_id,
        state="on",
        attributes=b"{}",
    )


def _enqueue(writer: LTSSWriter, entity_id: str, state: str, offset: int) -> None:
    writer.enqueue(
        entity_id, (T0 + timedelta(seconds=offset)).timestamp(), State(entity_id, state)
    )


def _wait_for(condition: Callable[[], bool], timeout: float = 15) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.05)


@pytest.fixture
def writer(db_url: str) -> Iterator[LTSSWriter]:
    engine, with_location = setup_database(db_url, 1)
    writer = LTSSWriter(engine, with_location=with_location)
    yield writer
    if writer.is_alive():
        writer.stop()
        writer.join(10)
    engine.dispose()


@pytest.mark.database
def test_bad_row_does_not_drop_the_batch(
    writer: LTSSWriter, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    # entity_id longer than the VARCHAR(255) column
    writer._write_rows(
        [_row("sensor.a"), _row("sensor." + "x" * 300), _row("sensor.b")]
    )

    assert [row["entity_id"] for row in fetch_rows(db_engine)] == [
        "sensor.a",
        "sensor.b",
    ]
    assert "retrying one by one" in caplog.text
    assert "Error saving state" in caplog.text


@pytest.mark.database
def test_duplicate_rows_are_ignored(writer: LTSSWriter, db_engine: Engine) -> None:
    writer._write_rows([_row("sensor.a"), _row("sensor.a")])
    writer._write_rows([_row("sensor.a"), _row("sensor.a", 1)])

    assert len(fetch_rows(db_engine)) == 2


@pytest.mark.database
def test_thread_flushes_queue_on_stop(writer: LTSSWriter, db_engine: Engine) -> None:
    for i in range(2500):
        _enqueue(writer, "sensor.counter", str(i), i)
    writer.start()
    writer.stop()
    writer.join(10)

    assert not writer.is_alive()
    rows = fetch_rows(db_engine)
    assert len(rows) == 2500
    assert rows[-1]["state"] == "2499"


@pytest.mark.database
def test_nul_in_attributes_is_stored(writer: LTSSWriter, db_engine: Engine) -> None:
    writer.enqueue(
        "sensor.ble", T0.timestamp(), State("sensor.ble", "on", {"name": "B\x00LE"})
    )
    writer.start()
    writer.stop()
    writer.join(10)

    assert fetch_rows(db_engine)[0]["attributes"] == {"name": "B\ufffdLE"}


@pytest.mark.database
def test_full_queue_drops_oldest(
    writer: LTSSWriter, db_engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    with patch("custom_components.ltss.writer.MAX_QUEUE_SIZE", 3):
        for i in range(5):
            _enqueue(writer, "sensor.counter", str(i), i)
        writer.start()
        writer.stop()
        writer.join(10)

    assert [row["state"] for row in fetch_rows(db_engine)] == ["2", "3", "4"]
    assert "dropped the 2 oldest states" in caplog.text


@pytest.mark.database
def test_waits_for_the_database_to_come_back(
    writer: LTSSWriter,
    db_url: str,
    db_engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A real outage: the database refuses connections for a while."""
    caplog.set_level(logging.DEBUG, logger="custom_components.ltss")
    admin = create_engine(
        normalize_db_url(db_url).set(database="template1"),
        isolation_level="AUTOCOMMIT",
    )
    with patch("custom_components.ltss.writer.RETRY_WAIT", 0.1):
        writer.start()
        _enqueue(writer, "sensor.a", "before", 0)
        _wait_for(lambda: len(fetch_rows(db_engine)) == 1)

        try:
            with admin.connect() as conn:
                conn.execute(text("ALTER DATABASE postgres ALLOW_CONNECTIONS false"))
                conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = 'postgres'"
                    )
                )
            db_engine.dispose()

            for i in range(1, 4):
                _enqueue(writer, "sensor.a", "during", i)
            _wait_for(lambda: "Database still unreachable" in caplog.text)
        finally:
            with admin.connect() as conn:
                conn.execute(text("ALTER DATABASE postgres ALLOW_CONNECTIONS true"))
            admin.dispose()

        _wait_for(lambda: "Database connection restored" in caplog.text)
        writer.stop()
        writer.join(10)

    assert [row["state"] for row in fetch_rows(db_engine)] == [
        "before",
        "during",
        "during",
        "during",
    ]
    assert caplog.text.count("Lost the database connection") == 1


def test_stop_during_outage_gives_up(caplog: pytest.LogCaptureFixture) -> None:
    # Nothing listens on port 1
    writer = LTSSWriter(
        create_db_engine("postgresql://ltss@127.0.0.1:1/ltss"), with_location=False
    )
    with patch("custom_components.ltss.writer.RETRY_WAIT", 0.1):
        for i in range(3):
            _enqueue(writer, "sensor.a", str(i), i)
        writer.start()
        _wait_for(lambda: "Lost the database connection" in caplog.text)
        writer.stop()
        writer.join(10)

    assert not writer.is_alive()
    assert "3 states were not saved" in caplog.text
