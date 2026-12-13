"""Tests for setting up LTSS and recording states end to end."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from sqlalchemy import Engine
from sqlalchemy.exc import NoSuchTableError

from custom_components.ltss.const import CONF_CHUNK_TIME_INTERVAL, CONF_DB_URL, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from .common import FLAVORS, all_flavors, fetch_rows

FILTER = {"domains": [], "entities": [], "entity_globs": []}


def _entry(db_url: str, **options) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DB_URL: db_url},
        options={
            CONF_CHUNK_TIME_INTERVAL: 86_400_000_000,
            "include": FILTER,
            "exclude": FILTER,
            **options,
        },
    )


@pytest.mark.database
@all_flavors
async def test_records_states(
    hass: HomeAssistant, db_url: str, db_engine: Engine, db_flavor: str
) -> None:
    entry = _entry(
        db_url,
        include={**FILTER, "domains": ["sensor", "device_tracker"]},
        exclude={**FILTER, "entity_globs": ["sensor.ignored_*"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED

    hass.states.async_set("sensor.power", "42", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.power", "43", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.unknown", "unknown")
    hass.states.async_set("sensor.ignored_x", "1")
    hass.states.async_set("light.not_included", "on")
    hass.states.async_set(
        "device_tracker.phone", "home", {"latitude": 52.5, "longitude": 13.4}
    )
    hass.states.async_remove("sensor.power")
    await hass.async_block_till_done()

    # Unloading flushes the queue
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED

    rows = fetch_rows(db_engine)
    assert [(row["entity_id"], row["state"]) for row in rows] == [
        ("sensor.power", "42"),
        ("sensor.power", "43"),
        ("device_tracker.phone", "home"),
    ]
    assert rows[0]["attributes"] == {"unit_of_measurement": "W"}

    tracker = rows[2]
    if FLAVORS[db_flavor][1]:
        assert tracker["location"] == "POINT(13.4 52.5)"
        assert tracker["attributes"] == {}
    else:
        assert "location" not in tracker
        assert tracker["attributes"] == {"latitude": 52.5, "longitude": 13.4}


@pytest.mark.database
async def test_final_write_flushes(
    hass: HomeAssistant, db_url: str, db_engine: Engine
) -> None:
    entry = _entry(db_url)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)

    hass.states.async_set("sensor.last", "1")
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()

    assert not entry.runtime_data.is_alive()
    assert [row["entity_id"] for row in fetch_rows(db_engine)] == ["sensor.last"]
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.database
async def test_yaml_import(
    hass: HomeAssistant, db_url: str, issue_registry: ir.IssueRegistry
) -> None:
    assert await async_setup_component(
        hass,
        DOMAIN,
        {
            DOMAIN: {
                CONF_DB_URL: db_url,
                "include": {"domains": ["sensor"]},
            }
        },
    )
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {CONF_DB_URL: db_url}
    assert entry.options["include"]["domains"] == ["sensor"]
    assert entry.options[CONF_CHUNK_TIME_INTERVAL] == 2_592_000_000_000
    assert issue_registry.async_get_issue(
        HOMEASSISTANT_DOMAIN, f"deprecated_yaml_{DOMAIN}"
    )

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_retry_when_database_unreachable(hass: HomeAssistant) -> None:
    entry = _entry("postgresql://ltss@127.0.0.1:1/ltss")
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_error_on_invalid_url(hass: HomeAssistant) -> None:
    entry = _entry("mysql://ltss@127.0.0.1/ltss")
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_retry_on_other_database_errors(hass: HomeAssistant) -> None:
    entry = _entry("postgresql://ltss@127.0.0.1/ltss")
    entry.add_to_hass(hass)

    with patch(
        "custom_components.ltss.setup_database",
        side_effect=NoSuchTableError("ltss"),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
