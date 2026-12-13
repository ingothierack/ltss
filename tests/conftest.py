"""Fixtures for LTSS tests.

Database tests start PostgreSQL containers through testcontainers (Docker, or
Podman with DOCKER_HOST set). They are skipped when no container runtime is
available.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
import pytest_socket
from sqlalchemy import Engine, create_engine, text
from testcontainers.community.postgres import PostgresContainer

from custom_components.ltss.database import normalize_db_url

from .common import FLAVORS


@contextmanager
def _container_runtime_access() -> Iterator[None]:
    """Allow talking to the container runtime despite pytest-socket.

    pytest-homeassistant only allows connecting to 127.0.0.1, which also blocks
    the Docker/Podman unix socket. Restore its restriction afterwards.
    """
    pytest_socket.socket_allow_hosts(["127.0.0.1"], allow_unix_socket=True)
    try:
        yield
    finally:
        pytest_socket.socket_allow_hosts(["127.0.0.1"])


@pytest.fixture(scope="session")
def start_database() -> Iterator[Callable[[str], str]]:
    """Return a function starting (once per session) a database of a flavor."""
    containers: dict[str, PostgresContainer] = {}
    urls: dict[str, str] = {}

    def _start(flavor: str) -> str:
        if flavor in urls:
            return urls[flavor]
        try:
            with _container_runtime_access():
                container = PostgresContainer(
                    FLAVORS[flavor][0],
                    username="postgres",
                    password="ltss",
                    driver=None,
                )
                container.start()
                port = container.get_exposed_port(5432)
        except Exception as err:
            pytest.skip(f"Cannot start a {flavor} container: {err}")
        containers[flavor] = container
        urls[flavor] = f"postgresql://postgres:ltss@127.0.0.1:{port}/postgres"
        return urls[flavor]

    yield _start

    with _container_runtime_access():
        for container in containers.values():
            container.stop()


@pytest.fixture
def db_flavor(request: pytest.FixtureRequest) -> str:
    """Database flavor, parametrize indirectly to change it."""
    return getattr(request, "param", "postgres")


@pytest.fixture
def db_url(start_database: Callable[[str], str], db_flavor: str) -> Iterator[str]:
    """URL of an empty database of the requested flavor."""
    url = start_database(db_flavor)
    yield url
    engine = create_engine(normalize_db_url(url))
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS ltss CASCADE"))
    engine.dispose()


@pytest.fixture
def db_engine(db_url: str) -> Iterator[Engine]:
    """Engine to inspect the test database."""
    engine = create_engine(normalize_db_url(db_url))
    yield engine
    engine.dispose()
