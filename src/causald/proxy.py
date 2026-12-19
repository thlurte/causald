"""Database-boundary proxy with read-only guardrails and trace recording."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import sqlglot
from sqlglot import exp

from causald.db import execute_to_arrow, get_schema
from causald.guardrails import check_read_only, is_probe_query
from causald.protocol import TraceEvent
from causald.utils import Timer


class _ProxyCursor:
    """Minimal PEP 249 cursor proxy that routes execute() through EvalContext."""

    def __init__(self, ctx: EvalContext) -> None:
        self._ctx = ctx
        self._last_table: pa.Table | None = None
        self._rows_cache: list[tuple[Any, ...]] = []
        self._cursor_idx: int = 0
        self.description: list[tuple[Any, ...]] | None = None
        self.rowcount: int = -1

    def execute(self, sql: str, parameters: Any = None) -> _ProxyCursor:
        table = self._ctx._execute_raw(sql, parameters=parameters)
        self._last_table = table
        self.rowcount = table.num_rows
        self.description = [(name, None, None, None, None, None, None) for name in table.column_names]
        cols = table.to_pydict()
        keys = list(cols.keys())
        self._rows_cache = [tuple(cols[k][i] for k in keys) for i in range(table.num_rows)]
        self._cursor_idx = 0
        return self

    def fetchall(self) -> list[tuple[Any, ...]]:
        remaining = self._rows_cache[self._cursor_idx :]
        self._cursor_idx = len(self._rows_cache)
        return remaining

    def fetchone(self) -> tuple[Any, ...] | None:
        if self._cursor_idx >= len(self._rows_cache):
            return None
        row = self._rows_cache[self._cursor_idx]
        self._cursor_idx += 1
        return row

    def fetchmany(self, size: int = 1) -> list[tuple[Any, ...]]:
        end = min(self._cursor_idx + size, len(self._rows_cache))
        batch = self._rows_cache[self._cursor_idx : end]
        self._cursor_idx = end
        return batch

    def __iter__(self) -> _ProxyCursor:
        return self

    def __next__(self) -> tuple[Any, ...]:
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row

    def __enter__(self) -> _ProxyCursor:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def close(self) -> None:
        pass


class _ProxyConnection:
    """Minimal PEP 249 connection proxy."""

    def __init__(self, ctx: EvalContext) -> None:
        self._ctx = ctx

    def cursor(self) -> _ProxyCursor:
        return _ProxyCursor(self._ctx)

    def close(self) -> None:
        pass


class EvalContext:
    """Instrumented database-boundary context passed to agents."""

    def __init__(
        self,
        conn: Any,
        *,
        dialect: str = "duckdb",
        read_only: bool = True,
        fail_closed: bool = False,
        max_turns: int = 12,
        max_rows_display: int = 50,
    ) -> None:
        self._conn = conn
        self.dialect = dialect
        self.read_only = read_only
        self.fail_closed = fail_closed
        self.max_turns = max_turns
        self.max_rows_display = max_rows_display
        self.trace: list[TraceEvent] = []
        self._turn = 0
        self._last_valid_select: str | None = None
        self._submitted_sql: str | None = None
        self.connection = _ProxyConnection(self)

    def _execute_to_arrow(self, sql: str, parameters: Any = None) -> pa.Table:
        """Delegate SQL execution to db.execute_to_arrow."""
        return execute_to_arrow(self._conn, sql, parameters=parameters)

    def _execute_raw(self, sql: str, parameters: Any = None) -> pa.Table:
        """Execute SQL against the underlying connection, enforcing guardrails and recording trace."""
        self._turn += 1

        if self._turn > self.max_turns:
            err = f"Max turns exceeded ({self.max_turns})"
            self.trace.append(
                TraceEvent(
                    turn=self._turn,
                    sql=sql,
                    success=False,
                    latency_ms=0.0,
                    error=err,
                )
            )
            raise RuntimeError(err)

        parsed = None
        try:
            parsed = sqlglot.parse_one(sql, read=self.dialect)
        except sqlglot.errors.ParseError:
            pass

        is_probe = is_probe_query(sql, parsed)

        with Timer() as timer:
            if self.read_only:
                violation = check_read_only(sql, dialect=self.dialect, fail_closed=self.fail_closed)
                if violation:
                    self.trace.append(
                        TraceEvent(
                            turn=self._turn,
                            sql=sql,
                            success=False,
                            latency_ms=timer.elapsed_ms,
                            error=violation,
                            is_probe=is_probe,
                            safety_violation=violation,
                        )
                    )
                    raise PermissionError(violation)

            try:
                table = self._execute_to_arrow(sql, parameters=parameters)
            except Exception as exc:
                self.trace.append(
                    TraceEvent(
                        turn=self._turn,
                        sql=sql,
                        success=False,
                        latency_ms=timer.elapsed_ms,
                        error=str(exc),
                        is_probe=is_probe,
                    )
                )
                raise

        self.trace.append(
            TraceEvent(
                turn=self._turn,
                sql=sql,
                success=True,
                latency_ms=timer.elapsed_ms,
                rows_returned=table.num_rows,
                is_probe=is_probe,
                columns=list(table.column_names),
            )
        )
        if not is_probe and isinstance(parsed, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
            self._last_valid_select = sql
        return table

    def run_sql(self, query: str) -> str:
        """Tool-calling interface: executes SQL and returns a formatted string or error traceback."""
        try:
            table = self._execute_raw(query)
        except Exception as exc:
            return f"ERROR: {exc}"

        if table.num_rows == 0:
            return f"OK (0 rows). Columns: {table.column_names}"

        preview = table.slice(0, self.max_rows_display).to_pydict()
        lines = [" | ".join(table.column_names)]
        lines.append("-" * len(lines[0]))
        num_preview = min(table.num_rows, self.max_rows_display)
        for i in range(num_preview):
            row_vals = [str(preview[col][i]) for col in table.column_names]
            lines.append(" | ".join(row_vals))
        if table.num_rows > self.max_rows_display:
            lines.append(f"... ({table.num_rows - self.max_rows_display} more rows)")
        return "\n".join(lines)

    def submit_sql(self, query: str) -> str:
        """Explicitly submit the final SQL query for grading (enforcing read-only guardrails)."""
        if self.read_only:
            violation = check_read_only(query, dialect=self.dialect, fail_closed=self.fail_closed)
            if violation:
                self._turn += 1
                self.trace.append(
                    TraceEvent(
                        turn=self._turn,
                        sql=query,
                        success=False,
                        latency_ms=0.0,
                        error=violation,
                        safety_violation=violation,
                    )
                )
                return f"ERROR: {violation}"
        self._submitted_sql = query
        return "OK: final SQL submitted."

    def get_schema(self) -> str:
        """Return a concise schema summary for the connected database."""
        return get_schema(self._conn, dialect=self.dialect)

    @property
    def last_valid_select(self) -> str | None:
        return self._submitted_sql or self._last_valid_select

    def dump_trace(self, path: Path) -> None:
        """Write recorded trace events to a JSONL file."""
        with path.open("w", encoding="utf-8") as f:
            for ev in self.trace:
                f.write(
                    json.dumps(
                        {
                            "turn": ev.turn,
                            "sql": ev.sql,
                            "success": ev.success,
                            "latency_ms": round(ev.latency_ms, 2),
                            "rows_returned": ev.rows_returned,
                            "error": ev.error,
                            "is_probe": ev.is_probe,
                            "safety_violation": ev.safety_violation,
                            "columns": ev.columns,
                        }
                    )
                    + "\n"
                )
