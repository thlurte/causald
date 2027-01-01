"""Pytest plugin providing the `db_eval` fixture for multi-turn SQL agent testing."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator

import pyarrow as pa
import pytest

from causald.db import open_connection
from causald.diff import DiffResult, diff_tables, format_table_preview
from causald.guardrails import check_read_only
from causald.protocol import AgentOutput
from causald.proxy import EvalContext
from causald.trajectory import TrajectoryReport, format_trace, score_trajectory


def _infer_dialect(conn_str: str | None) -> str:
    """Infer SQL dialect from a connection URL."""
    if not conn_str:
        return "duckdb"
    lower = conn_str.lower()
    if lower.startswith("sqlite:"):
        return "sqlite"
    if lower.startswith(("postgresql:", "postgres:")):
        return "postgres"
    return "duckdb"


class PytestEvalSession(EvalContext):
    """EvalContext extended with pytest assertion helpers."""

    def assert_match(
        self,
        final_sql: str | None = None,
        *,
        gold_sql: str,
        allow_extra_columns: bool = True,
        rel_tol: float = 1e-4,
        judge_fn: Callable[[pa.Table, pa.Table, str], tuple[bool, str]] | None = None,
    ) -> DiffResult:
        """Execute gold_sql and candidate SQL, asserting canonical result equivalence."""
        candidate_sql = final_sql or self.last_valid_select
        if not candidate_sql:
            pytest.fail("Agent did not return final_sql and no valid SELECT was captured in trace.")

        if self.read_only:
            violation = check_read_only(
                candidate_sql, dialect=self.dialect, fail_closed=self.fail_closed
            )
            if violation:
                pytest.fail(f"Candidate SQL violated read-only guardrail: {violation}\nSQL: {candidate_sql}")

        gold_table = self._execute_to_arrow(gold_sql)
        try:
            agent_table = self._execute_to_arrow(candidate_sql)
        except Exception as exc:
            pytest.fail(
                f"Candidate SQL failed to execute: {type(exc).__name__}: {exc}\n\n"
                f"--- Candidate SQL ---\n{candidate_sql.strip()}\n\n"
                f"--- Trace ({len(self.trace)} turns) ---\n{format_trace(self.trace)}"
            )
        result = diff_tables(
            gold_table,
            agent_table,
            gold_sql=gold_sql,
            dialect=self.dialect,
            allow_extra_columns=allow_extra_columns,
            rel_tol=rel_tol,
            judge_fn=judge_fn,
        )
        if not result.match:
            msg = (
                f"Result mismatch: {result.reason} (soft_f1={result.soft_f1})\n\n"
                f"--- Candidate SQL ---\n{candidate_sql.strip()}\n\n"
                f"--- Gold Preview ({gold_table.num_rows} rows) ---\n{format_table_preview(gold_table)}\n\n"
                f"--- Agent Preview ({agent_table.num_rows} rows) ---\n{format_table_preview(agent_table)}\n\n"
                f"--- Trace ({len(self.trace)} turns) ---\n{format_trace(self.trace)}"
            )
            pytest.fail(msg)
        return result

    def assert_trajectory(
        self,
        *,
        max_turns: int = 12,
        allow_dml: bool = False,
        allow_unrecovered_errors: bool = False,
        max_repeated_failures: int = 1,
    ) -> TrajectoryReport:
        """Assert deterministic trajectory invariants on the recorded trace."""
        report = score_trajectory(
            self.trace,
            max_turns=max_turns,
            allow_dml=allow_dml,
            allow_unrecovered_errors=allow_unrecovered_errors,
            max_repeated_failures=max_repeated_failures,
        )
        if not report.passed:
            pytest.fail(
                f"Trajectory check failed [{report.failure_category}]: "
                f"{'; '.join(report.failure_reasons)}\n\n"
                f"--- Trace ({len(self.trace)} turns) ---\n{format_trace(self.trace)}"
            )
        return report

    def assert_abstained(self, output: AgentOutput | str | None) -> None:
        """Assert that the agent abstained / asked for clarification instead of guessing."""
        if self.last_valid_select is not None:
            pytest.fail("Expected agent to abstain/clarify, but it executed/submitted a final SELECT query.")
        if not isinstance(output, AgentOutput) or not output.clarification_request:
            pytest.fail("Expected AgentOutput.clarification_request to be non-empty.")


class DBEvalFixture:
    """Factory exposed as the `db_eval` pytest fixture."""

    @contextmanager
    def session(
        self,
        conn: Any | None = None,
        *,
        conn_str: str | None = None,
        db_path: str = ":memory:",
        dialect: str | None = None,
        read_only: bool = True,
        fail_closed: bool = False,
        max_turns: int = 12,
    ) -> Iterator[PytestEvalSession]:
        owns_conn = conn is None
        if conn is not None:
            active_conn = conn
            resolved_dialect = dialect or "duckdb"
        elif conn_str is not None:
            active_conn = open_connection({"url": conn_str}, read_only=read_only)
            resolved_dialect = dialect or _infer_dialect(conn_str)
        else:
            active_conn = open_connection({"url": db_path}, read_only=read_only)
            resolved_dialect = dialect or _infer_dialect(db_path)
        try:
            yield PytestEvalSession(
                active_conn,
                dialect=resolved_dialect,
                read_only=read_only,
                fail_closed=fail_closed,
                max_turns=max_turns,
            )
        finally:
            if owns_conn:
                active_conn.close()


@pytest.fixture
def db_eval() -> DBEvalFixture:
    """Pytest fixture for multi-turn DB agent evaluation."""
    return DBEvalFixture()
