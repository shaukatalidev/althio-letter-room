import os

import psycopg
from psycopg.rows import dict_row

DEFAULT_URL = "postgresql://letterroom:letterroom@localhost:5432/letterroom"


def database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_URL)


def connect(url: str | None = None, **kwargs) -> psycopg.Connection:
    return psycopg.connect(url or database_url(), row_factory=dict_row, **kwargs)
