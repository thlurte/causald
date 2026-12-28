"""Database connection opening, Arrow execution, and schema inspection."""

from __future__ import annotations

import os
import sqlite3
from typing import Any

import duckdb
import pyarrow as pa

from causald.fixtures import load_retail_traps, load_tpch


def open_connection(db_cfg: dict[str, Any], *, read_only: bool = False) -> Any:
    """Open a PEP 249 connection from suite config (DuckDB, SQLite, or Postgres)."""
    fixture = db_cfg.get("fixture")
    url = os.path.expandvars(str(db_cfg.get("url", ":memory:")))
    if url.startswith("sqlite:///"):
        path = url.removeprefix("sqlite:///")
        if read_only and path != ":memory:":
            return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        return sqlite3.connect(path)
    if url.startswith(("postgresql://", "postgres://")):
        try:
            import psycopg  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "Postgres URLs require psycopg. Install with: uv add psycopg[binary]"
            ) from exc
        conn = psycopg.connect(url)
        if read_only:
            conn.execute("SET TRANSACTION READ ONLY")
        return conn

    db_file = url.removeprefix("duckdb:///")
    conn = duckdb.connect(db_file, read_only=read_only and db_file != ":memory:")
    if fixture == "tpch":
        load_tpch(conn, sf=float(db_cfg.get("sf", 0.01)))
    elif fixture == "retail_traps":
        load_retail_traps(conn)
    return conn


def _rows_to_arrow(names: list[str], rows: list[Any]) -> pa.Table:
    """Keep columns by position, even when a join returns the same name twice."""
    arrays = [pa.array([row[i] for row in rows]) for i in range(len(names))]
    return pa.Table.from_arrays(arrays, names=names)


def execute_to_arrow(conn: Any, sql: str, parameters: Any = None) -> pa.Table:
    """Execute SQL on any PEP 249 connection (with DuckDB fast-path) and return a PyArrow Table."""
    if parameters is None and hasattr(conn, "sql"):
        rel = conn.sql(sql)
        return rel.arrow().read_all() if rel is not None else pa.table({})

    cur = conn.cursor()
    try:
        if parameters is not None:
            cur.execute(sql, parameters)
        else:
            cur.execute(sql)
        if not cur.description:
            return pa.table({})
        col_names = [desc[0] for desc in cur.description]
        return _rows_to_arrow(col_names, cur.fetchall())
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
