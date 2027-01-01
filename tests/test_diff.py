"""Unit tests for the 4-layer canonical diff engine."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pyarrow as pa
import pytest

from causald.diff import _values_equal, diff_tables


def test_temporal_unification_date_and_string() -> None:
    gold = pa.table({"dt": [dt.date(2026, 7, 1), dt.date(2026, 8, 15)]})
    agent = pa.table({"order_date": ["2026-08-15T00:00:00Z", "2026-07-01 00:00:00.000000"]})
    res = diff_tables(gold, agent)
    assert res.match is True


def test_exact_integers_prevent_large_id_false_positive() -> None:
    gold = pa.table({"order_id": [100000001, 100000002]})
    agent = pa.table({"order_id": [100000001, 100000003]})
    res = diff_tables(gold, agent)
    assert res.match is False


def test_rounding_aware_float_and_decimal() -> None:
    gold = pa.table({"avg_price": [Decimal("14.29"), Decimal("20.00")]})
    agent = pa.table({"avg_price": [14.285714, 20.0]})
    res = diff_tables(gold, agent)
    assert res.match is True

    # Symmetric: agent rounded, gold unrounded
    res_sym = diff_tables(agent, gold)
    assert res_sym.match is True


def test_rounding_requires_two_decimal_places_and_a_precision_gap() -> None:
    for a, b in [(0.1, 0.149), (0.1, 0.051), (1.23, 1.234), (-0.5, -0.549)]:
        left = pa.table({"val": [a]})
        right = pa.table({"val": [b]})
        assert not diff_tables(left, right).match
        assert not diff_tables(right, left).match

    assert _values_equal(1.23, 1.2344)
    assert _values_equal(1.23444444, 1.23)
    assert not _values_equal(0.001234, 0.0012344, abs_tol=0)
    assert _values_equal(0.1, 0.100001)  # normal tolerance still applies


def test_decimal_nan_is_null() -> None:
    nan = Decimal("NaN")
    assert _values_equal(nan, None)
    assert _values_equal(float("nan"), nan)
    assert not _values_equal(nan, Decimal("1.23"))
    assert not _values_equal(0.1, nan)


def test_whole_float_does_not_false_positive_on_rounding() -> None:
    gold = pa.table({"val": [10.0]})
    agent = pa.table({"val": [10.4]})
    res = diff_tables(gold, agent)
    assert res.match is False


def test_soft_f1_partial_credit_on_row_mismatch() -> None:
    gold = pa.table({"k": ["a", "b"], "v": [1, 2]})
    agent = pa.table({"k": ["a", "b", "c"], "v": [1, 2, 3]})
    res = diff_tables(gold, agent)
    assert res.match is False
    # 2 TP, 3 pred, 2 gold -> P=2/3, R=1.0 -> F1=0.8
    assert res.soft_f1 == 0.8


def test_row_consistent_column_alignment_backtracking() -> None:
    # Both columns have the same multiset {0, 1}, but row pairing differs
    gold = pa.table({"a": [1, 0], "b": [0, 1], "val": [10, 20]})
    agent = pa.table({"x": [0, 1], "y": [1, 0], "v": [10, 20]})
    res = diff_tables(gold, agent)
    assert res.match is True
    assert res.column_mapping == {0: 1, 1: 0, 2: 2}


def test_cascading_judge_only_runs_on_failure() -> None:
    called = False

    def judge(g: pa.Table, a: pa.Table, reason: str) -> tuple[bool, str]:
        nonlocal called
        called = True
        return True, "Pivoted equivalent"

    # Passing case: judge must NOT be called
    gold = pa.table({"x": [1, 2]})
    agent = pa.table({"x": [2, 1]})
    res_pass = diff_tables(gold, agent, judge_fn=judge)
    assert res_pass.match is True
    assert called is False

    # Failing case (shape mismatch): judge IS called
    pivoted = pa.table({"c1": [1], "c2": [2]})
    res_judge = diff_tables(gold, pivoted, judge_fn=judge)
    assert res_judge.match is True
    assert res_judge.judge_used is True
    assert called is True


def test_currency_and_percent_string_normalization() -> None:
    gold = pa.table({"rev": [1234.5, 99.99], "rate": [0.15, 0.1429]})
    agent = pa.table({"rev": ["$1,234.50", "€99.99"], "rate": ["15%", "14.29%"]})
    res = diff_tables(gold, agent)
    assert res.match is True


def test_named_month_date_normalization() -> None:
    gold = pa.table({"dt": [dt.date(2026, 7, 1), dt.date(2026, 8, 15)]})
    agent = pa.table({"dt": ["Jul 1, 2026", "15 August 2026"]})
    res = diff_tables(gold, agent)
    assert res.match is True


@pytest.mark.parametrize(
    "gold_sql",
    [
        "SELECT x FROM a UNION SELECT x FROM b ORDER BY x",
        "SELECT x FROM a UNION ALL SELECT x FROM b UNION ALL SELECT x FROM c ORDER BY x",
        "SELECT x FROM a INTERSECT SELECT x FROM b ORDER BY x",
        "SELECT x FROM a EXCEPT SELECT x FROM b ORDER BY x",
        "WITH a AS (SELECT 1 AS x) SELECT x FROM a UNION ALL SELECT x FROM b ORDER BY x LIMIT 5",
        "(SELECT x FROM a UNION ALL SELECT x FROM b) ORDER BY x",
    ],
)
def test_set_operation_order_by_enforces_row_order(gold_sql: str) -> None:
    gold = pa.table({"x": [1, 2]})
    assert diff_tables(gold, pa.table({"y": [1, 2]}), gold_sql=gold_sql).match is True

    res = diff_tables(gold, pa.table({"y": [2, 1]}), gold_sql=gold_sql)
    assert res.match is False
    assert res.order_sensitive is True


@pytest.mark.parametrize(
    "gold_sql",
    [
        "SELECT x FROM a UNION ALL SELECT x FROM b",
        "SELECT x FROM a UNION ALL (SELECT x FROM b ORDER BY x LIMIT 1)",
        "WITH a AS (SELECT x FROM t ORDER BY x) SELECT x FROM a UNION ALL SELECT x FROM b",
    ],
)
def test_set_operation_without_top_level_order_by_ignores_row_order(gold_sql: str) -> None:
    gold = pa.table({"x": [1, 2]})
    res = diff_tables(gold, pa.table({"y": [2, 1]}), gold_sql=gold_sql)
    assert res.match is True
    assert res.order_sensitive is False
