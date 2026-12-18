from contextlib import contextmanager

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import ROOT, settings

_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            settings.database_url,
            min_size=1,
            max_size=10,
            kwargs={"row_factory": dict_row},
            open=True,
        )
    return _pool


@contextmanager
def tx():
    with pool().connection() as conn, conn.transaction():
        yield conn


def migrate() -> None:
    sql = (ROOT / "tenure" / "schema.sql").read_text()
    with tx() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(4243)")
        conn.execute(sql)
