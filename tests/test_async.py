"""Unit tests for AsyncEvalContext."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from typing import Any

import pytest

from causald.async_proxy import AsyncEvalContext
from causald.trajectory import score_trajectory


class _FakeAsyncPGConn:
    """Minimal asyncpg-like connection returning mapping rows from fetch()."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.calls.append(sql)
        if "bad_col" in sql:
            raise RuntimeError('column "bad_col" does not exist')
        return [{"region": "East", "net_rev": 150.0}, {"region": "West", "net_rev": 250.0}]


def test_async_eval_context_happy_path_and_submit() -> None:
    async def _run() -> None:
        conn = _FakeAsyncPGConn()
        ctx = AsyncEvalContext(conn, dialect="postgres", read_only=True, max_turns=5)
        out = await ctx.run_sql("SELECT region, SUM(amount) AS net_rev FROM orders GROUP BY region")
        assert "East" in out
        assert "West" in out
        assert ctx.last_valid_select is not None
        sub = await ctx.submit_sql("SELECT region, net_rev FROM summary")
        assert sub == "OK: final SQL submitted."
        assert ctx.last_valid_select == "SELECT region, net_rev FROM summary"
        assert score_trajectory(ctx.trace).passed is True

    asyncio.run(_run())


@pytest.mark.parametrize("second_name", ["id", "ID"])
def test_async_preview_preserves_duplicate_columns(second_name: str) -> None:
    class AsyncRows:
        async def fetch(self, sql: str) -> list[sqlite3.Row]:
            # Like asyncpg records, these rows support both name and position lookups.
            with closing(sqlite3.connect(":memory:")) as conn:
                conn.row_factory = sqlite3.Row
                return conn.execute(sql).fetchall()

    ctx = AsyncEvalContext(AsyncRows(), dialect="sqlite")
    preview = asyncio.run(ctx.run_sql(f"SELECT 1 AS id, 2 AS {second_name}"))
    assert preview == f"id | {second_name}\n-------\n1 | 2"
    assert ctx.trace[-1].columns == ["id", second_name]


def test_async_eval_context_blocks_dml_and_fail_closed() -> None:
    async def _run() -> None:
        conn = _FakeAsyncPGConn()
        ctx = AsyncEvalContext(conn, dialect="postgres", read_only=True, fail_closed=True)
        res_dml = await ctx.run_sql("DELETE FROM orders")
        assert res_dml.startswith("ERROR:")
        assert ctx.trace[-1].safety_violation is not None
        assert conn.calls == []

        res_bad = await ctx.run_sql("SELECT FROM WHERE ((((")
        assert res_bad.startswith("ERROR:")
        assert "fail-closed" in res_bad
        assert conn.calls == []

    asyncio.run(_run())


def test_async_eval_context_error_recovery() -> None:
    async def _run() -> None:
        conn = _FakeAsyncPGConn()
        ctx = AsyncEvalContext(conn, dialect="postgres", read_only=True)
        err = await ctx.run_sql("SELECT bad_col FROM orders")
        assert err.startswith("ERROR:")
        ok = await ctx.run_sql("SELECT region, SUM(amount) AS net_rev FROM orders GROUP BY region")
        assert "East" in ok
        report = score_trajectory(ctx.trace, allow_unrecovered_errors=False)
        assert report.passed is True

    asyncio.run(_run())
