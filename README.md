Long Time State Storage (LTSS) for Home Assistant
=================================================

Store the states of your entities in PostgreSQL, efficiently and for as long as you
like. When available, [TimescaleDB](https://www.timescale.com/) is used for
time-series storage (hypertable) and [PostGIS](https://postgis.net/) for locations.

LTSS is not a replacement for the Home Assistant recorder, but an alternative to the
InfluxDB integration for long term storage:

* Plain SQL: works with the [SQL integration](https://www.home-assistant.io/integrations/sql/)
  and with [Grafana](https://grafana.com/docs/grafana/latest/datasources/postgres/).
* Every state change is a row, attributes are stored as JSONB.

> Fork of [freol35241/ltss](https://github.com/freol35241/ltss), which is no longer
> maintained, modernized for Home Assistant 2026.12.

## Requirements

* Home Assistant **2026.12** or newer.
* PostgreSQL, optionally with the TimescaleDB and PostGIS extensions. The
  [timescale/timescaledb-ha](https://hub.docker.com/r/timescale/timescaledb-ha) image
  ships both.

LTSS detects the extensions when it creates its table. Creating the extensions
needs superuser privileges on the first start only; afterwards a regular user with
access to the `ltss` table is enough.

## Installation

With the [Marketplace](https://www.home-assistant.io/integrations/marketplace) (it
replaces HACS in Home Assistant 2026.12): add `https://github.com/ingothierack/ltss`
as a custom repository of category *Integration*, install *Long Time State Storage
(LTSS)* and restart Home Assistant. Adding a custom repository needs a GitHub account
connected to the Marketplace. New releases show up as updates.

Coming from `freol35241/ltss`: remove it from the Marketplace first, the `ltss`
folder can only belong to one repository. Removing it only deletes the files, your
data and configuration stay. That repository is archived and gets no updates.

Manually: copy `custom_components/ltss` to the `custom_components` folder of your
Home Assistant configuration and restart.

## Configuration

*Settings → Devices & services → Add integration → Long Time State Storage (LTSS)*,
then enter the database URL:

    postgresql://USER:PASSWORD@HOST:5432/DB_NAME

The connection is checked before the entry is created. To point LTSS at another
database later, use *Reconfigure* on the integration.

By default **every entity is recorded**. Choose what to record with *Configure*
(options):

| Option | Description |
|---|---|
| Chunk time interval | Time span of a TimescaleDB chunk, 30 days by default. Applies to new chunks; ignored without TimescaleDB. |
| Include: domains / entities / entity patterns | Record only these. Patterns are globs such as `sensor.weather_*`. |
| Exclude: domains / entities / entity patterns | Never record these. |

The filters follow the usual Home Assistant
[include/exclude rules](https://www.home-assistant.io/integrations/recorder/#configure-filter).
States `unknown` and removed entities are not recorded. Changing the options
reloads the integration.

If the database cannot be reached at startup, Home Assistant keeps retrying the
setup in the background. If it goes away while running, LTSS waits for it and
writes the queued states once it is back. Up to 50,000 states are kept in memory
meanwhile; beyond that the oldest are dropped, and a warning is logged.

## Upgrading from 2.x (YAML)

An existing `ltss:` section in `configuration.yaml` is imported on the first start,
including `chunk_time_interval` and the include/exclude filters. A repair issue then
asks you to remove the YAML section; afterwards it is ignored.

Breaking changes:

* Home Assistant 2026.12 or newer is required.
* The database driver is now [psycopg 3](https://www.psycopg.org/psycopg3/) instead of
  psycopg2. `postgresql://`, `postgres://` and `postgresql+psycopg2://` URLs are
  converted automatically.
* Configured through the UI; YAML is only imported once.

The table layout is unchanged, existing tables are used as they are. Tables created
by LTSS 1.x are migrated automatically.

**Back up your database before upgrading.**

## Table layout

A single table `ltss`, a [hypertable](https://docs.timescale.com/use-timescale/latest/hypertables/)
when TimescaleDB is available:

| Column | Type | Notes |
|:---|:---|:---|
| time | timestamp with time zone | primary key, with `entity_id` |
| entity_id | varchar(255) | primary key, index `(entity_id, time DESC)` |
| state | varchar(255) | index |
| attributes | JSONB | GIN index. NUL characters (rejected by PostgreSQL) are replaced by `U+FFFD`, as in `state` |
| location | geometry(POINT, 4326) | PostGIS only, from the `latitude`/`longitude` attributes, which are then removed from `attributes` |

Example, the daily average of a sensor:

```sql
SELECT time_bucket('1 day', time) AS day, avg(state::float) AS value
FROM ltss
WHERE entity_id = 'sensor.outdoor_temperature' AND state ~ '^-?[0-9.]+$'
GROUP BY day
ORDER BY day;
```

## Development

[uv](https://docs.astral.sh/uv/) and Python 3.14:

    uv sync
    uv run ruff format && uv run ruff check
    uv run pytest

The tests use [pytest-homeassistant](https://github.com/home-assistant/core/tree/dev/packages/pytest-homeassistant),
which is released together with Home Assistant: bump `homeassistant` and
`pytest-homeassistant` in `pyproject.toml` to the same version.

Database tests start PostgreSQL, PostGIS, TimescaleDB and TimescaleDB-HA containers
with [testcontainers](https://testcontainers-python.readthedocs.io/) and are skipped
without a container runtime. With Podman:

    export DOCKER_HOST=unix://$(podman machine inspect --format '{{.ConnectionInfo.PodmanSocket.Path}}')
    export TESTCONTAINERS_RYUK_DISABLED=true
    uv run pytest

`uv run pytest -m "not database"` runs only the tests that need no database.

## Credits

Originally written by [freol35241](https://github.com/freol35241/ltss). Thanks to the
authors of the Home Assistant [recorder](https://github.com/home-assistant/core/tree/dev/homeassistant/components/recorder)
for a great starting point.
