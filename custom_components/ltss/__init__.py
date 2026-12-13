"""Long Time State Storage (LTSS): record states to PostgreSQL/TimescaleDB."""

import logging
from typing import Any

import probatio
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.const import (
    CONF_EXCLUDE,
    CONF_INCLUDE,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_STATE_CHANGED,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entityfilter import (
    INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA,
    EntityFilter,
    convert_include_exclude_filter,
)
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CHUNK_TIME_INTERVAL,
    CONF_DB_URL,
    DEFAULT_CHUNK_TIME_INTERVAL,
    DOMAIN,
    TITLE,
)
from .database import InvalidDatabaseURL, setup_database
from .writer import LTSSWriter

_LOGGER = logging.getLogger(__name__)

SHUTDOWN_TIMEOUT = 30

CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA.extend(
            {
                probatio.Required(CONF_DB_URL): cv.string,
                probatio.Optional(
                    CONF_CHUNK_TIME_INTERVAL, default=DEFAULT_CHUNK_TIME_INTERVAL
                ): cv.positive_int,
            }
        )
    },
    extra=probatio.ALLOW_EXTRA,
)

type LTSSConfigEntry = ConfigEntry[LTSSWriter]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Import a YAML configuration, if any."""
    if DOMAIN in config:
        hass.async_create_task(_async_import(hass, config[DOMAIN]))
    return True


async def _async_import(hass: HomeAssistant, conf: dict[str, Any]) -> None:
    await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=conf
    )
    async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={"domain": DOMAIN, "integration_title": TITLE},
    )


def build_entity_filter(options: dict[str, Any]) -> EntityFilter:
    """Build the entity filter from config entry options."""
    return convert_include_exclude_filter(
        INCLUDE_EXCLUDE_BASE_FILTER_SCHEMA(
            {
                key: options[key]
                for key in (CONF_INCLUDE, CONF_EXCLUDE)
                if key in options
            }
        )
    )


async def async_setup_entry(hass: HomeAssistant, entry: LTSSConfigEntry) -> None:
    """Set up LTSS from a config entry."""
    try:
        engine, with_location = await hass.async_add_executor_job(
            setup_database,
            entry.data[CONF_DB_URL],
            entry.options.get(CONF_CHUNK_TIME_INTERVAL, DEFAULT_CHUNK_TIME_INTERVAL),
        )
    except InvalidDatabaseURL as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="invalid_url",
            translation_placeholders={"error": str(err)},
        ) from err
    except OperationalError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err.orig or err)},
        ) from err
    except SQLAlchemyError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="setup_failed",
            translation_placeholders={"error": str(getattr(err, "orig", None) or err)},
        ) from err

    writer = LTSSWriter(engine, with_location=with_location)
    writer.start()
    entry.runtime_data = writer

    entity_filter = build_entity_filter(dict(entry.options))

    @callback
    def _event_filter(data: EventStateChangedData) -> bool:
        new_state = data["new_state"]
        return (
            new_state is not None
            and new_state.state != STATE_UNKNOWN
            and entity_filter(data["entity_id"])
        )

    @callback
    def _async_state_changed(event: Event[EventStateChangedData]) -> None:
        if (new_state := event.data["new_state"]) is not None:
            writer.enqueue(
                event.data["entity_id"], event.time_fired_timestamp, new_state
            )

    async def _async_shutdown(_: Event) -> None:
        await _async_stop_writer(hass, writer)

    entry.async_on_unload(
        hass.bus.async_listen(
            EVENT_STATE_CHANGED, _async_state_changed, event_filter=_event_filter
        )
    )
    # Stop as late as possible to also record the states set while shutting down
    entry.async_on_unload(
        hass.bus.async_listen(EVENT_HOMEASSISTANT_FINAL_WRITE, _async_shutdown)
    )


async def async_unload_entry(hass: HomeAssistant, entry: LTSSConfigEntry) -> None:
    """Unload a config entry, flushing queued states."""
    await _async_stop_writer(hass, entry.runtime_data)


async def _async_stop_writer(hass: HomeAssistant, writer: LTSSWriter) -> None:
    if not writer.is_alive():
        return
    writer.stop()
    await hass.async_add_executor_job(writer.join, SHUTDOWN_TIMEOUT)
    if writer.is_alive():
        _LOGGER.warning(
            "LTSS writer did not finish within %s seconds, queued states may be lost",
            SHUTDOWN_TIMEOUT,
        )
