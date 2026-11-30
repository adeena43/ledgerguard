"""Supabase Postgres access with plain SQL (psycopg 3)."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row

from .config import require, settings


# Fail fast instead of hanging forever when the network to Supabase drops:
#   connect_timeout -> give up connecting after 15 s
#   keepalives      -> the OS notices a dead connection (~1 min) and the query raises instead of waiting
CONNECT_KW = dict(connect_timeout=15, keepalives=1, keepalives_idle=20, keepalives_interval=5,
                  keepalives_count=3)


@contextmanager
def get_conn() -> Iterator[psycopg.Connection]:
    require("db_url")
    # prepare_threshold=None -> no server-side prepared statements (safe with Supabase poolers)
    conn = psycopg.connect(
        settings.db_url, autocommit=True, row_factory=dict_row, prepare_threshold=None, **CONNECT_KW
    )
    try:
        yield conn
    finally:
        conn.close()


def fetch_all(sql: str, params: tuple | dict | None = None) -> list[dict[str, Any]]:
    with get_conn() as conn:
        return conn.execute(sql, params).fetchall()


def fetch_one(sql: str, params: tuple | dict | None = None) -> dict[str, Any] | None:
    with get_conn() as conn:
        return conn.execute(sql, params).fetchone()


def execute(sql: str, params: tuple | dict | None = None) -> None:
    with get_conn() as conn:
        conn.execute(sql, params)


def to_vector(v: list[float]) -> str:
    """Format a Python list as a pgvector literal: '[0.1,0.2,...]' (cast with ::vector in SQL)."""
    return "[" + ",".join(f"{x:.7f}" for x in v) + "]"
