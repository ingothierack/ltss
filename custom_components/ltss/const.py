"""Constants for the Long Time State Storage (LTSS) integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "ltss"
TITLE: Final = "Long Time State Storage (LTSS)"

CONF_DB_URL: Final = "db_url"
CONF_CHUNK_TIME_INTERVAL: Final = "chunk_time_interval"

# TimescaleDB chunk interval, stored in microseconds for compatibility with the
# historic YAML option.
DEFAULT_CHUNK_TIME_INTERVAL: Final = int(timedelta(days=30) / timedelta(microseconds=1))

TABLE_NAME: Final = "ltss"

# Writer thread tuning
MAX_BATCH_SIZE: Final = 1000
# States kept in memory while the database is unreachable, the oldest are dropped
MAX_QUEUE_SIZE: Final = 50_000
RETRY_WAIT: Final = 3.0
