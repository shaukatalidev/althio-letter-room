import uuid
from contextlib import contextmanager

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from letter_room.db.conn import connect, database_url
from letter_room.db.migrate import migrate


@contextmanager
def fresh_database():
    """A new, migrated database, dropped afterwards."""
    base = database_url()
    try:
        admin = psycopg.connect(base, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as e:
        pytest.skip(
            f"Postgres not reachable at DATABASE_URL ({e}). Run `docker compose up -d postgres`."
        )
    name = f"letterroom_test_{uuid.uuid4().hex[:8]}"
    admin.execute(f'CREATE DATABASE "{name}"')
    url = make_conninfo(**{**conninfo_to_dict(base), "dbname": name})
    try:
        migrate(url)
        yield url
    finally:
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        admin.close()


@pytest.fixture(scope="session")
def db_url():
    """A fresh database for this test session. tests/hatchet gets its own, so rows other tests
    leave behind (an extra kite in the catalog, say) can't change what a letter means there."""
    with fresh_database() as url:
        yield url


@pytest.fixture
def db(db_url):
    """A connection whose work is rolled back after each test."""
    with connect(db_url) as conn:
        yield conn
        conn.rollback()
