"""Database connection opening, Arrow execution, and schema inspection."""

from __future__ import annotations

import os
import sqlite3
from typing import Any

import duckdb
import pyarrow as pa

from causald.fixtures import load_retail_traps, load_tpch


def open_connection(db_cfg: dict[str, Any]) -> Any:
    """Open a PEP 249 connection from suite config (DuckDB, SQLite, or Postgres)."""
    fixture = db_cfg.get("fixture")
    url = os.path.expandvars(str(db_cfg.get("url", ":memory:")))
    if url.startswith("sqlite:///"):
        return sqlite3.connect(url.removeprefix("sqlite:///"))
    if url.startswith(("postgresql://", "postgres://")):
        try:
            import psycopg  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "Postgres URLs require psycopg. Install with: uv add psycopg[binary]"
            ) from exc
        return psycopg.connect(url)

    conn = duckdb.connect(url.removeprefix("duckdb:///"))
    if fixture == "tpch":
        load_tpch(conn, sf=float(db_cfg.get("sf", 0.01)))
    elif fixture == "retail_traps":
        load_retail_traps(conn)
    return conn


def execute_to_arrow(conn: Any, sql: str) -> pa.Table:
    """Execute SQL on any PEP 249 connection (with DuckDB fast-path) and return a PyArrow Table."""
    if hasattr(conn, "sql"):
        rel = conn.sql(sql)
        return rel.arrow().read_all() if rel is not None else pa.table({})

    cur = conn.cursor()
    try:
        cur.execute(sql)
        if not cur.description:
            return pa.table({})
        col_names = [desc[0] for desc in cur.description]
        rows = cur.fetchall()
        if not rows:
            return pa.table({name: pa.array([]) for name in col_names})
        cols = {name: [row[i] for row in rows] for i, name in enumerate(col_names)}
        return pa.table(cols)
    finally:
        cur.close()


def get_schema(conn: Any, dialect: str = "duckdb") -> str:
    """Return a concise schema summary for the connected database."""
    if dialect == "sqlite":
        tbl = execute_to_arrow(
            conn, "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"
        )
        data = tbl.to_pydict()
        return "\n".join(data.get("sql", []))

    tbl = execute_to_arrow(
        conn,
        "SELECT table_name, column_name, data_type "
        "FROM information_schema.columns "
        "WHERE table_schema NOT IN ('information_schema', 'pg_catalog') "
        "ORDER BY table_name, ordinal_position",
    )
    data = tbl.to_pydict()
    tables: dict[str, list[str]] = {}
    for t_name, c_name, dtype in zip(
        data.get("table_name", []),
        data.get("column_name", []),
        data.get("data_type", []),
    ):
        tables.setdefault(t_name, []).append(f"{c_name}: {dtype}")
    return "\n".join(f"{t_name}({', '.join(cols)})" for t_name, cols in tables.items())
