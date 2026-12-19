"""Async evaluation context for asyncpg-style connections and async agents."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import sqlglot

from causald.db import execute_to_arrow
from causald.guardrails import check_read_only, is_probe_query
from causald.protocol import TraceEvent
from causald.proxy import Timer


async def _async_execute_to_arrow(conn: Any, sql: str, parameters: Any = None) -> pa.Table:
    """Execute SQL on an asyncpg-style connection (or sync PEP 249 fallback) to Arrow."""
    fetch_fn = getattr(conn, "fetch", None)
    if fetch_fn is not None and inspect.iscoroutinefunction(fetch_fn):
        rows = await fetch_fn(sql, *parameters) if parameters else await fetch_fn(sql)
        if not rows:
            return pa.table({})
        keys = list(rows[0].keys())
        return pa.table({k: [r[k] for r in rows] for k in keys})
    return execute_to_arrow(conn, sql, parameters=parameters)


class AsyncEvalContext:
    """Async equivalent of EvalContext for async agents and asyncpg-style connections."""

    def __init__(
        self,
        conn: Any,
        *,
        dialect: str = "postgres",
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

    @property
    def last_valid_select(self) -> str | None:
        """Return submitted SQL if present, else the last successful non-probe SELECT."""
        return self._submitted_sql or self._last_valid_select

    async def _execute_to_arrow(self, sql: str, parameters: Any = None) -> pa.Table:
        return await _async_execute_to_arrow(self._conn, sql, parameters=parameters)

    async def _execute_raw(self, sql: str, parameters: Any = None) -> pa.Table:
        self._turn += 1
        if self._turn > self.max_turns:
            err = f"Max turns exceeded ({self.max_turns})"
            self.trace.append(
                TraceEvent(turn=self._turn, sql=sql, success=False, latency_ms=0.0, error=err)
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
                violation = check_read_only(
                    sql, dialect=self.dialect, fail_closed=self.fail_closed
                )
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
                table = await self._execute_to_arrow(sql, parameters=parameters)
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
                columns=list(table.column_names),
                is_probe=is_probe,
            )
        )
        if not is_probe:
            self._last_valid_select = sql
        return table

    async def run_sql(self, query: str) -> str:
        """Async tool interface returning a formatted preview or ERROR string."""
        try:
            table = await self._execute_raw(query)
        except Exception as exc:
            return f"ERROR: {exc}"
        if table.num_rows == 0:
            return f"(0 rows) columns={table.column_names}"
        preview = table.slice(0, self.max_rows_display).to_pydict()
        lines = [" | ".join(table.column_names)]
        lines.append("-" * len(lines[0]))
        num_preview = min(table.num_rows, self.max_rows_display)
        for i in range(num_preview):
            lines.append(" | ".join(str(preview[col][i]) for col in table.column_names))
        if table.num_rows > self.max_rows_display:
            lines.append(f"... ({table.num_rows - self.max_rows_display} more rows)")
        return "\n".join(lines)

    async def submit_sql(self, query: str) -> str:
        """Explicitly submit the final SQL query for grading (enforcing read-only guardrails)."""
        if self.read_only:
            violation = check_read_only(
                query, dialect=self.dialect, fail_closed=self.fail_closed
            )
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

    def dump_trace(self, path: Path | str) -> None:
        """Write the recorded trace as JSONL."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as f:
            for event in self.trace:
                f.write(json.dumps(event.__dict__) + "\n")
