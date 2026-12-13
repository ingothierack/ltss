"""Config flow for Long Time State Storage (LTSS)."""

from datetime import timedelta
import logging
from typing import Any, override

import probatio
from sqlalchemy.exc import SQLAlchemyError

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_DOMAINS, CONF_ENTITIES, CONF_EXCLUDE, CONF_INCLUDE
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv, selector
from homeassistant.helpers.entityfilter import (
    CONF_ENTITY_GLOBS,
    INCLUDE_EXCLUDE_FILTER_SCHEMA_INNER,
)

from .const import (
    CONF_CHUNK_TIME_INTERVAL,
    CONF_DB_URL,
    DEFAULT_CHUNK_TIME_INTERVAL,
    DOMAIN,
    TITLE,
)
from .database import InvalidDatabaseURL, validate_connection

_LOGGER = logging.getLogger(__name__)

MICROSECOND = timedelta(microseconds=1)

DB_URL_SCHEMA = probatio.Schema(
    {probatio.Required(CONF_DB_URL): selector.TextSelector()}
)

DEFAULT_OPTIONS: dict[str, Any] = {
    CONF_CHUNK_TIME_INTERVAL: DEFAULT_CHUNK_TIME_INTERVAL,
    CONF_INCLUDE: INCLUDE_EXCLUDE_FILTER_SCHEMA_INNER({}),
    CONF_EXCLUDE: INCLUDE_EXCLUDE_FILTER_SCHEMA_INNER({}),
}


async def _async_validate_db_url(hass: HomeAssistant, db_url: str) -> dict[str, str]:
    """Try to connect, return form errors."""
    try:
        await hass.async_add_executor_job(validate_connection, db_url)
    except InvalidDatabaseURL:
        return {CONF_DB_URL: "invalid_url"}
    except SQLAlchemyError as err:
        _LOGGER.debug("Cannot connect to %s: %s", db_url, err)
        return {"base": "cannot_connect"}
    except Exception:
        _LOGGER.exception("Unexpected error while validating the database URL")
        return {"base": "unknown"}
    return {}


class LTSSConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for LTSS."""

    VERSION = 1

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> LTSSOptionsFlow:
        """Get the options flow for this handler."""
        return LTSSOptionsFlow()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up LTSS from the UI."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _async_validate_db_url(self.hass, user_input[CONF_DB_URL])
            if not errors:
                return self.async_create_entry(
                    title=TITLE, data=user_input, options=DEFAULT_OPTIONS
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(DB_URL_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a YAML configuration.

        The connection is not validated: if the database is unavailable, the setup
        of the entry is retried later instead of losing the configuration.
        """
        return self.async_create_entry(
            title=TITLE,
            data={CONF_DB_URL: import_data[CONF_DB_URL]},
            options={
                CONF_CHUNK_TIME_INTERVAL: import_data.get(
                    CONF_CHUNK_TIME_INTERVAL, DEFAULT_CHUNK_TIME_INTERVAL
                ),
                CONF_INCLUDE: INCLUDE_EXCLUDE_FILTER_SCHEMA_INNER(
                    import_data.get(CONF_INCLUDE, {})
                ),
                CONF_EXCLUDE: INCLUDE_EXCLUDE_FILTER_SCHEMA_INNER(
                    import_data.get(CONF_EXCLUDE, {})
                ),
            },
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the database URL."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _async_validate_db_url(self.hass, user_input[CONF_DB_URL])
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates=user_input
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                DB_URL_SCHEMA, user_input or entry.data
            ),
            errors=errors,
        )


def _filter_section(domains: list[str]) -> section:
    return section(
        probatio.Schema(
            {
                probatio.Optional(CONF_DOMAINS): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=domains,
                        multiple=True,
                        custom_value=True,
                        sort=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                probatio.Optional(CONF_ENTITIES): selector.EntitySelector(
                    selector.EntitySelectorConfig(multiple=True)
                ),
                probatio.Optional(CONF_ENTITY_GLOBS): selector.TextSelector(
                    selector.TextSelectorConfig(multiple=True)
                ),
            }
        ),
        {"collapsed": False},
    )


def _to_duration(microseconds: int) -> dict[str, int]:
    seconds = microseconds // 1_000_000
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return {"days": days, "hours": hours, "minutes": minutes, "seconds": seconds}


class LTSSOptionsFlow(OptionsFlowWithReload):
    """Handle LTSS options: which entities to record and the chunk size."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            interval = cv.time_period_dict(user_input[CONF_CHUNK_TIME_INTERVAL])
            if interval <= timedelta(0):
                errors[CONF_CHUNK_TIME_INTERVAL] = "invalid_chunk_time_interval"
            else:
                return self.async_create_entry(
                    data={
                        CONF_CHUNK_TIME_INTERVAL: int(interval / MICROSECOND),
                        CONF_INCLUDE: INCLUDE_EXCLUDE_FILTER_SCHEMA_INNER(
                            user_input.get(CONF_INCLUDE, {})
                        ),
                        CONF_EXCLUDE: INCLUDE_EXCLUDE_FILTER_SCHEMA_INNER(
                            user_input.get(CONF_EXCLUDE, {})
                        ),
                    }
                )

        options = {**DEFAULT_OPTIONS, **self.config_entry.options}
        selected = {
            *options[CONF_INCLUDE][CONF_DOMAINS],
            *options[CONF_EXCLUDE][CONF_DOMAINS],
        }
        domains = sorted(
            selected | {state.domain for state in self.hass.states.async_all()}
        )
        schema = probatio.Schema(
            {
                probatio.Required(CONF_CHUNK_TIME_INTERVAL): selector.DurationSelector(
                    selector.DurationSelectorConfig(enable_day=True)
                ),
                probatio.Required(CONF_INCLUDE): _filter_section(domains),
                probatio.Required(CONF_EXCLUDE): _filter_section(domains),
            }
        )
        suggested = {
            CONF_CHUNK_TIME_INTERVAL: _to_duration(options[CONF_CHUNK_TIME_INTERVAL]),
            CONF_INCLUDE: options[CONF_INCLUDE],
            CONF_EXCLUDE: options[CONF_EXCLUDE],
        }
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or suggested
            ),
            errors=errors,
        )
