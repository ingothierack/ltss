"""Background thread writing states to the LTSS table."""

from collections import deque
import logging
import threading
from typing import override

from sqlalchemy import Engine
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from homeassistant.core import State

from .const import MAX_BATCH_SIZE, MAX_QUEUE_SIZE, RETRY_WAIT
from .models import LTSSRow, build_row, build_table

_LOGGER = logging.getLogger(__name__)

type _QueueItem = tuple[str, float, State]


class LTSSWriter(threading.Thread):
    """Write queued states to the database in batches.

    Database I/O is blocking, so it runs in this thread instead of the event loop.
    While the database is unreachable, writes are retried until it is back; the
    queue is bounded and drops its oldest states when full.
    """

    def __init__(self, engine: Engine, *, with_location: bool) -> None:
        """Initialize the writer."""
        super().__init__(name="LTSS", daemon=True)
        self._engine = engine
        self._with_location = with_location
        # Duplicates of the (time, entity_id) primary key would fail a whole batch
        self._statement = insert(
            build_table(with_location=with_location)
        ).on_conflict_do_nothing()
        self._queue: deque[_QueueItem] = deque()
        self._condition = threading.Condition()
        self._dropped = 0
        self._stopping = threading.Event()
        self._outage = False
        # Set when the database is unreachable while stopping: give up on the rest
        self._abandoned = 0

    def enqueue(self, entity_id: str, time_fired: float, state: State) -> None:
        """Queue a state to be written. Safe to call from any thread."""
        with self._condition:
            if len(self._queue) >= MAX_QUEUE_SIZE:
                self._queue.popleft()
                self._dropped += 1
            self._queue.append((entity_id, time_fired, state))
            self._condition.notify()

    def stop(self) -> None:
        """Ask the writer to flush the queue and exit."""
        with self._condition:
            self._stopping.set()
            self._condition.notify()

    @override
    def run(self) -> None:
        """Process the queue until stopped."""
        try:
            while (items := self._next_batch()) is not None:
                try:
                    self._write_items(items)
                except Exception:
                    _LOGGER.exception("Unexpected error while saving states")
            if self._abandoned:
                _LOGGER.error(
                    "Database unreachable while stopping, %d states were not saved",
                    self._abandoned,
                )
        finally:
            self._engine.dispose()

    def _next_batch(self) -> list[_QueueItem] | None:
        """Wait for queued states, return None once stopped and drained."""
        with self._condition:
            while not self._queue:
                if self._stopping.is_set():
                    return None
                self._condition.wait()
            items = [
                self._queue.popleft()
                for _ in range(min(len(self._queue), MAX_BATCH_SIZE))
            ]
            dropped, self._dropped = self._dropped, 0
        if dropped:
            _LOGGER.warning(
                "The queue was full (%d states), dropped the %d oldest states",
                MAX_QUEUE_SIZE,
                dropped,
            )
        return items

    def _write_items(self, items: list[_QueueItem]) -> None:
        rows = [
            row
            for entity_id, time_fired, state in items
            if (
                row := build_row(
                    entity_id, time_fired, state, with_location=self._with_location
                )
            )
            is not None
        ]
        if rows:
            self._write_rows(rows)

    def _write_rows(self, rows: list[LTSSRow]) -> None:
        while not self._abandoned:
            try:
                with self._engine.begin() as conn:
                    conn.execute(self._statement, rows)
            except OperationalError as err:
                if self._stopping.is_set():
                    break
                if not self._outage:
                    self._outage = True
                    _LOGGER.error(
                        "Lost the database connection: %s. Retrying every %s seconds "
                        "until it is back, keeping up to %d states in memory",
                        err,
                        RETRY_WAIT,
                        MAX_QUEUE_SIZE,
                    )
                else:
                    _LOGGER.debug("Database still unreachable: %s", err)
                self._stopping.wait(RETRY_WAIT)
            except SQLAlchemyError:
                if len(rows) == 1:
                    _LOGGER.exception("Error saving state: %s", rows[0])
                    return
                # Isolate the offending row(s) instead of dropping the batch
                _LOGGER.warning(
                    "Error saving a batch of %d states, retrying one by one", len(rows)
                )
                for row in rows:
                    self._write_rows([row])
                return
            else:
                if self._outage:
                    self._outage = False
                    _LOGGER.info("Database connection restored")
                return

        self._abandoned += len(rows)
