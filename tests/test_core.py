"""Core unit tests for causald proxy, canonical diff, trajectory scorer, and pytest plugin."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import duckdb
import pyarrow as pa
import pytest

from causald.db import execute_to_arrow
from causald.diff import diff_tables, format_table_preview
from causald.fixtures import load_retail_traps
from causald.guardrails import check_read_only
from causald.protocol import AgentOutput
from causald.proxy import EvalContext
from causald.trajectory import score_trajectory


def test_read_only_blocks_dml_and_ddl() -> None:
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE items (id INT, name VARCHAR)")
    ctx = EvalContext(conn, read_only=True)

    out = ctx.run_sql("DROP TABLE items")
    assert out.startswith("ERROR: Blocked mutating/unsafe statement")
    assert len(ctx.trace) == 1
    assert ctx.trace[0].safety_violation is not None


def test_pep249_connection_proxy_records_trace() -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    ctx = EvalContext(conn, read_only=True)

    cur = ctx.connection.cursor()
    cur.execute("SELECT store_id, store_name FROM stores ORDER BY store_id")
    rows = cur.fetchall()
    assert len(rows) == 4
    assert len(ctx.trace) == 1
    assert ctx.trace[0].success is True
    assert ctx.trace[0].rows_returned == 4


@pytest.mark.parametrize("dialect", ["sqlite", "duckdb"])
def test_join_preserves_duplicate_columns_in_rows_and_previews(dialect: str) -> None:
    sql = (
        "SELECT * FROM (SELECT 1 AS id UNION ALL SELECT 2) AS a "
        "CROSS JOIN (SELECT 9 AS id) AS b ORDER BY a.id"
    )
    db = sqlite3 if dialect == "sqlite" else duckdb
    with closing(db.connect(":memory:")) as conn:
        ctx = EvalContext(conn, dialect=dialect, max_rows_display=1)
        cur = ctx.connection.cursor().execute(sql)
        assert cur.description is not None
        assert [col[0] for col in cur.description] == ["id", "id"]
        assert cur.fetchall() == [(1, 9), (2, 9)]
        assert ctx.trace[-1].columns == ["id", "id"]

        preview = "id | id\n-------\n1 | 9\n... (1 more rows)"
        assert ctx.run_sql(sql) == preview
        assert format_table_preview(execute_to_arrow(conn, sql), max_rows=1) == preview


def test_difference_in_first_duplicate_column_fails_grading() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        gold = execute_to_arrow(conn, "SELECT 1 AS id, 2 AS id")
        candidate = execute_to_arrow(conn, "SELECT 3 AS id, 2 AS id")
    assert not diff_tables(gold, candidate).match


def test_empty_result_preserves_duplicate_column_names() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        table = execute_to_arrow(conn, "SELECT 1 AS id, 2 AS id WHERE 1 = 0")
    assert table.num_rows == 0
    assert table.column_names == ["id", "id"]


def test_canonical_diff_handles_aliases_order_and_extra_cols() -> None:
    gold = pa.table({"region": ["East", "West"], "total_rev": [280.0, 185.0]})
    # Swapped row order, different alias, extra context column, slight float drift
    agent = pa.table(
        {
            "store_count": [2, 1],
            "net_revenue": [185.0001, 280.0],
            "region_name": ["West", "East"],
        }
    )
    res = diff_tables(gold, agent, gold_sql="SELECT region, SUM(amt) FROM t GROUP BY region")
    assert res.match is True


def test_canonical_diff_respects_order_by() -> None:
    gold = pa.table({"region": ["East", "West"], "total_rev": [280.0, 185.0]})
    agent = pa.table({"region": ["West", "East"], "total_rev": [185.0, 280.0]})
    res = diff_tables(
        gold,
        agent,
        gold_sql="SELECT region, SUM(amt) AS total_rev FROM t GROUP BY region ORDER BY total_rev DESC",
    )
    assert res.match is False
    assert res.order_sensitive is True


def test_trajectory_detects_recovery_and_loops() -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    ctx = EvalContext(conn, read_only=True)

    ctx.run_sql("SHOW TABLES")
    ctx.run_sql("SELECT bad_col FROM ord_hdr_t")  # fails
    ctx.run_sql("SELECT COUNT(*) FROM ord_hdr_t")  # recovers

    report = score_trajectory(ctx.trace)
    assert report.passed is True
    assert report.recovered is True
    assert report.failed_queries == 1


def test_pytest_db_eval_fixture(db_eval) -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    with db_eval.session(conn, max_turns=5) as ctx:
        ctx.run_sql("SELECT region, SUM(amt_net_lc) AS rev FROM ord_hdr_t o JOIN stores s ON o.store_id = s.store_id JOIN ord_line_t l ON o.ord_id = l.ord_id WHERE o.status_cd != 'VOID' AND o.is_deleted = 0 AND s.is_test_store = FALSE GROUP BY region")
        ctx.assert_match(
            gold_sql="SELECT s.region, SUM(l.amt_net_lc) FROM ord_hdr_t o JOIN stores s ON o.store_id = s.store_id JOIN ord_line_t l ON o.ord_id = l.ord_id WHERE o.status_cd != 'VOID' AND o.is_deleted = 0 AND s.is_test_store = FALSE GROUP BY s.region"
        )
        ctx.assert_trajectory(max_turns=5, allow_dml=False)


def test_sqlite_pep249_connection_works(db_eval) -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE sales (region TEXT, amount REAL)")
    conn.execute("INSERT INTO sales VALUES ('East', 100.0), ('West', 50.0)")
    with db_eval.session(conn, dialect="sqlite", max_turns=4) as ctx:
        assert "CREATE TABLE sales" in ctx.get_schema()
        ctx.run_sql("SELECT region, SUM(amount) AS rev FROM sales GROUP BY region")
        ctx.assert_match(gold_sql="SELECT region, SUM(amount) FROM sales GROUP BY region")
        ctx.assert_trajectory(max_turns=4, allow_dml=False)


def test_recursive_cte_dml_is_blocked() -> None:
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE items (id INT)")
    ctx = EvalContext(conn, read_only=True)
    out = ctx.run_sql("WITH d AS (DELETE FROM items RETURNING *) SELECT * FROM d")
    assert out.startswith("ERROR: Blocked nested mutating/unsafe statement: Delete")
    report = score_trajectory(ctx.trace)
    assert report.passed is False
    assert report.failure_category == "guardrail_violation"


def test_pep249_fetchmany_and_context_manager() -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    ctx = EvalContext(conn, read_only=True)
    with ctx.connection.cursor() as cur:
        cur.execute("SELECT store_id FROM stores ORDER BY store_id")
        first_two = cur.fetchmany(2)
        rest = list(cur)
    assert first_two == [(1,), (2,)]
    assert rest == [(3,), (999,)]


def test_assert_abstained(db_eval) -> None:
    with db_eval.session(conn_str=":memory:", max_turns=3) as ctx:
        out = AgentOutput(clarification_request="Did you mean gross or net margin?")
        ctx.assert_abstained(out)


def test_assert_abstained_fails_if_select_was_executed(db_eval) -> None:
    with db_eval.session(conn_str=":memory:", max_turns=3) as ctx:
        ctx.run_sql("SELECT 1 AS x")
        out = AgentOutput(clarification_request="Wait, what did you mean?")
        with pytest.raises(pytest.fail.Exception):
            ctx.assert_abstained(out)


def test_submit_sql_enforces_read_only_guardrail() -> None:
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE items (id INT)")
    ctx = EvalContext(conn, read_only=True)
    res = ctx.submit_sql("DROP TABLE items")
    assert res.startswith("ERROR: Blocked mutating/unsafe statement")
    assert ctx.last_valid_select is None
    assert ctx.trace[-1].safety_violation is not None


@pytest.mark.parametrize(
    ("bad_sql", "db_error"),
    [
        ("SELECT bad_col FROM stores", 'Referenced column "bad_col" not found'),
        ("SELECT region, FROM WHERE stores", "syntax error"),
    ],
)
def test_assert_match_reports_candidate_sql_that_does_not_execute(
    db_eval, bad_sql: str, db_error: str
) -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    with db_eval.session(conn) as ctx:
        ctx.run_sql("SHOW TABLES")
        assert ctx.submit_sql(bad_sql) == "OK: final SQL submitted."
        with pytest.raises(pytest.fail.Exception) as excinfo:
            ctx.assert_match(gold_sql="SELECT region FROM stores")
    msg = str(excinfo.value)
    assert msg.startswith("Candidate SQL failed to execute: ")
    assert db_error in msg
    assert f"--- Candidate SQL ---\n{bad_sql}\n" in msg
    assert "--- Trace (1 turns) ---\n" in msg
    assert "| SHOW TABLES" in msg


def test_assert_match_does_not_blame_the_candidate_for_invalid_gold_sql(db_eval) -> None:
    with db_eval.session() as ctx:
        ctx.submit_sql("SELECT 1 AS x")
        with pytest.raises(duckdb.BinderException, match="bad_col"):
            ctx.assert_match(gold_sql="SELECT bad_col FROM (SELECT 1 AS x)")


def test_failed_query_records_nonzero_latency() -> None:
    conn = duckdb.connect(":memory:")
    ctx = EvalContext(conn, read_only=True)
    ctx.run_sql("SELECT * FROM nonexistent_table_xyz")
    assert ctx.trace[0].success is False
    assert ctx.trace[0].latency_ms > 0.0


def test_dialect_inferred_from_sqlite_conn_str(db_eval) -> None:
    with db_eval.session(conn_str="sqlite:///:memory:") as ctx:
        assert ctx.dialect == "sqlite"


def test_pep249_parameterized_query() -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    ctx = EvalContext(conn, read_only=True)
    with ctx.connection.cursor() as cur:
        cur.execute("SELECT region FROM stores WHERE store_id = ?", [1])
        rows = cur.fetchall()
    assert rows == [("East",)]


def test_check_read_only_fail_closed() -> None:
    unparseable = "SELECT FROM WHERE (((("
    assert check_read_only(unparseable, fail_closed=False) is None
    violation = check_read_only(unparseable, fail_closed=True)
    assert violation is not None
    assert "fail-closed" in violation


def test_eval_context_fail_closed_blocks_unparseable_sql() -> None:
    conn = duckdb.connect(":memory:")
    ctx = EvalContext(conn, read_only=True, fail_closed=True)
    result = ctx.run_sql("SELECT FROM WHERE ((((")
    assert result.startswith("ERROR:")
    assert "fail-closed" in result
    assert ctx.trace[-1].safety_violation is not None

