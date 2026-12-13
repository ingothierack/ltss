"""Tests for the LTSS config, reconfigure and options flows."""

from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from sqlalchemy.exc import OperationalError

from custom_components.ltss.const import (
    CONF_CHUNK_TIME_INTERVAL,
    CONF_DB_URL,
    DEFAULT_CHUNK_TIME_INTERVAL,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_IMPORT, SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

DB_URL = "postgresql://ltss:secret@db.local/ltss"
EMPTY_FILTER = {"domains": [], "entities": [], "entity_globs": []}


@pytest.fixture
def mock_validate() -> Iterator[MagicMock]:
    with patch("custom_components.ltss.config_flow.validate_connection") as mock:
        yield mock


@pytest.fixture
def mock_setup_entry() -> Iterator[AsyncMock]:
    with patch("custom_components.ltss.async_setup_entry", return_value=None) as mock:
        yield mock


async def test_user_flow(
    hass: HomeAssistant, mock_validate: MagicMock, mock_setup_entry: AsyncMock
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DB_URL: DB_URL}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_DB_URL: DB_URL}
    assert result["options"] == {
        CONF_CHUNK_TIME_INTERVAL: DEFAULT_CHUNK_TIME_INTERVAL,
        "include": EMPTY_FILTER,
        "exclude": EMPTY_FILTER,
    }
    mock_validate.assert_called_once_with(DB_URL)
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("db_url", "errors"),
    [
        ("not a url", {CONF_DB_URL: "invalid_url"}),
        ("mysql://user@host/db", {CONF_DB_URL: "invalid_url"}),
        # Nothing listens on port 1: fails fast, without a real server
        ("postgresql://ltss@127.0.0.1:1/ltss", {"base": "cannot_connect"}),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant, mock_setup_entry: AsyncMock, db_url: str, errors: dict
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DB_URL: db_url}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    # The flow recovers once the URL is fixed
    with patch("custom_components.ltss.config_flow.validate_connection"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_DB_URL: DB_URL}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_unexpected_error(
    hass: HomeAssistant, mock_validate: MagicMock
) -> None:
    mock_validate.side_effect = RuntimeError("boom")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DB_URL: DB_URL}
    )
    assert result["errors"] == {"base": "unknown"}


async def test_single_instance(hass: HomeAssistant) -> None:
    MockConfigEntry(domain=DOMAIN, data={CONF_DB_URL: DB_URL}).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_import_flow(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_IMPORT},
        data={
            CONF_DB_URL: DB_URL,
            CONF_CHUNK_TIME_INTERVAL: 86_400_000_000,
            "include": {"domains": ["sensor"], "entities": [], "entity_globs": []},
            "exclude": {"entity_globs": ["sensor.weather_*"]},
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_DB_URL: DB_URL}
    assert result["options"] == {
        CONF_CHUNK_TIME_INTERVAL: 86_400_000_000,
        "include": {"domains": ["sensor"], "entities": [], "entity_globs": []},
        "exclude": {
            "domains": [],
            "entities": [],
            "entity_globs": ["sensor.weather_*"],
        },
    }


async def test_reconfigure_flow(
    hass: HomeAssistant, mock_validate: MagicMock, mock_setup_entry: AsyncMock
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_DB_URL: DB_URL})
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM

    mock_validate.side_effect = OperationalError("SELECT 1", {}, Exception("down"))
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DB_URL: "postgresql://ltss@other/ltss"}
    )
    assert result["errors"] == {"base": "cannot_connect"}

    mock_validate.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DB_URL: "postgresql://ltss@other/ltss"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_DB_URL: "postgresql://ltss@other/ltss"}


async def test_options_flow(hass: HomeAssistant, mock_setup_entry: AsyncMock) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DB_URL: DB_URL},
        options={
            CONF_CHUNK_TIME_INTERVAL: DEFAULT_CHUNK_TIME_INTERVAL,
            "include": EMPTY_FILTER,
            "exclude": EMPTY_FILTER,
        },
    )
    entry.add_to_hass(hass)
    hass.states.async_set("light.kitchen", "on")

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    schema = result["data_schema"].schema
    interval_key = next(key for key in schema if key == CONF_CHUNK_TIME_INTERVAL)
    assert interval_key.description == {
        "suggested_value": {"days": 30, "hours": 0, "minutes": 0, "seconds": 0}
    }

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_CHUNK_TIME_INTERVAL: {"days": 0, "hours": 0, "minutes": 0},
            "include": {},
            "exclude": {},
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_CHUNK_TIME_INTERVAL: "invalid_chunk_time_interval"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_CHUNK_TIME_INTERVAL: {"days": 7, "hours": 12},
            "include": {"domains": ["light", "sensor"]},
            "exclude": {"entities": ["light.kitchen"], "entity_globs": ["sensor.x_*"]},
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_CHUNK_TIME_INTERVAL: 7.5 * 86_400_000_000,
        "include": {"domains": ["light", "sensor"], "entities": [], "entity_globs": []},
        "exclude": {
            "domains": [],
            "entities": ["light.kitchen"],
            "entity_globs": ["sensor.x_*"],
        },
    }
