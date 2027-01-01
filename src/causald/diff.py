"""3-Layer Canonical Result Comparison & Hybrid Grading Engine."""

from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable

import pyarrow as pa
import sqlglot
from sqlglot import exp

# Matches ISO-like dates/timestamps: YYYY-MM-DD[T| HH:MM:SS[.ffffff][Z|+HH:MM]]
_ISO_DATE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
# Unambiguous named-month date formats
_NAMED_DATE_FORMATS = ("%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y")
# Currency strings like "$1,234.50", "-$1,234.50", "€99.99", "£10.00"
_CURRENCY_RE = re.compile(r"^([+-]?)\s*[$€£¥₹]\s*(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)$")
# Percent strings like "15%", "-14.29%"
_PERCENT_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*%$")


@dataclass
class DiffResult:
    """Result of comparing an agent's output table against a gold table."""

    match: bool
    reason: str
    order_sensitive: bool
    soft_f1: float = 1.0
    column_mapping: dict[int, int] | None = None  # gold_col_idx -> agent_col_idx
    judge_used: bool = False


def has_top_level_order_by(sql: str, dialect: str = "duckdb") -> bool:
    """Return True if the SQL query has a top-level ORDER BY clause."""
    try:
        parsed = sqlglot.parse_one(sql, read=dialect)
    except sqlglot.errors.ParseError:
        return False
    # exp.Query also covers UNION / INTERSECT / EXCEPT and parenthesized queries
    return isinstance(parsed, exp.Query) and parsed.args.get("order") is not None


# ---------------------------------------------------------------------------
# Layer 1: Type-Aware Semantic Canonicalization
# ---------------------------------------------------------------------------


def _is_null(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and math.isnan(val):
        return True
    return False


def _try_parse_temporal(val: Any) -> tuple[dt.datetime, bool] | None:
    """Parse native date/datetime or ISO-like string into (utc_datetime, is_date_only)."""
    if isinstance(val, dt.datetime):
        aware = val.replace(tzinfo=dt.timezone.utc) if val.tzinfo is None else val.astimezone(dt.timezone.utc)
        return (aware, False)
    if isinstance(val, dt.date):
        return (dt.datetime(val.year, val.month, val.day, tzinfo=dt.timezone.utc), True)
    if isinstance(val, str):
        s = val.strip()
        if _ISO_DATE_RE.match(s):
            try:
                if len(s) == 10:
                    d = dt.date.fromisoformat(s)
                    return (dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc), True)
                parsed = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
                aware = (
                    parsed.replace(tzinfo=dt.timezone.utc)
                    if parsed.tzinfo is None
                    else parsed.astimezone(dt.timezone.utc)
                )
                return (aware, False)
            except ValueError:
                return None
        for fmt in _NAMED_DATE_FORMATS:
            try:
                d = dt.datetime.strptime(s, fmt).date()
                return (dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc), True)
            except ValueError:
                continue
    return None


def _try_parse_formatted_number(val: Any) -> float | None:
    """Parse currency ('$1,234.50') or percent ('15%' -> 0.15) strings into floats."""
    if not isinstance(val, str):
        return None
    s = val.strip()
    m_curr = _CURRENCY_RE.match(s)
    if m_curr:
        sign, num = m_curr.groups()
        return float(f"{sign}{num.replace(',', '')}")
    m_pct = _PERCENT_RE.match(s)
    if m_pct:
        return float(m_pct.group(1)) / 100.0
    return None


def _typed_sort_key(val: Any) -> tuple[int, int, Any]:
    """Typed sort key (no str(x) lexicographic traps)."""
    if _is_null(val):
        return (1, 0, 0)
    temp = _try_parse_temporal(val)
    if temp is not None:
        return (0, 1, temp[0].timestamp())
    if isinstance(val, bool):
        return (0, 2, int(val))
    if isinstance(val, (int, float, Decimal)):
        return (0, 3, float(val))
    formatted_num = _try_parse_formatted_number(val)
    if formatted_num is not None:
        return (0, 3, formatted_num)
    if isinstance(val, str):
        return (0, 4, val.strip())
    return (0, 5, str(val))


def _decimal_places(val: float) -> int | None:
    """Estimate decimal places of a float literal if <= 6, else None."""
    s = f"{val:.10f}".rstrip("0")
    if "." not in s:
        return 0
    frac = s.split(".")[1]
    return len(frac) if len(frac) <= 6 else None


def _values_equal(
    a: Any,
    b: Any,
    *,
    rel_tol: float = 1e-4,
    abs_tol: float = 1e-6,
    strip_strings: bool = True,
) -> bool:
    """Compare two cell values with NULL, temporal, exact-int, and rounding-aware float rules."""
    if _is_null(a) and _is_null(b):
        return True
    if _is_null(a) or _is_null(b):
        return False

    # Booleans must not be compared as ints
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b

    # Exact integers/IDs (prevents Spider 2.0 large-integer rel_tol false positives)
    if isinstance(a, int) and isinstance(b, int):
        return a == b

    # Numeric (int/float/Decimal) or formatted currency/percent strings
    num_a = float(a) if isinstance(a, (int, float, Decimal)) else _try_parse_formatted_number(a)
    num_b = float(b) if isinstance(b, (int, float, Decimal)) else _try_parse_formatted_number(b)
    if num_a is not None and num_b is not None:
        if math.isclose(num_a, num_b, rel_tol=rel_tol, abs_tol=abs_tol):
            return True
        # Symmetric rounding-aware check ONLY for explicit fractional decimals (da/db >= 1)
        # Prevents whole-number false positives like round(10.4, 0) == 10.0.
        da = _decimal_places(num_a)
        db = _decimal_places(num_b)
        if da is not None and da >= 1 and round(num_b, da) == num_a:
            return True
        if db is not None and db >= 1 and round(num_a, db) == num_b:
            return True
        return False

    # Temporal unification (at the coarser granularity if one side is date-only)
    ta = _try_parse_temporal(a)
    tb = _try_parse_temporal(b)
    if ta is not None and tb is not None:
        dt_a, date_only_a = ta
        dt_b, date_only_b = tb
        if date_only_a or date_only_b:
            return dt_a.date() == dt_b.date()
        return dt_a == dt_b

    # Strings
    if isinstance(a, str) and isinstance(b, str):
        return (a.strip() == b.strip()) if strip_strings else (a == b)

    return a == b


# ---------------------------------------------------------------------------
# Layer 2: Relation-Level Alignment (Row-Consistent Columns & Soft-F1)
# ---------------------------------------------------------------------------


def _columns_compatible(col_a: list[Any], col_b: list[Any], rel_tol: float = 1e-4) -> bool:
    """Quick filter: return True if sorted column multisets match."""
    if len(col_a) != len(col_b):
        return False
    sa = sorted(col_a, key=_typed_sort_key)
    sb = sorted(col_b, key=_typed_sort_key)
    return all(_values_equal(a, b, rel_tol=rel_tol) for a, b in zip(sa, sb))


def _rows_equal(row_a: list[Any], row_b: list[Any], rel_tol: float = 1e-4) -> bool:
    return all(_values_equal(a, b, rel_tol=rel_tol) for a, b in zip(row_a, row_b))


def _compute_soft_f1(
    gold_rows: list[list[Any]],
    agent_rows: list[list[Any]],
    rel_tol: float = 1e-4,
) -> float:
    """Compute multiset row-level Soft-F1 between aligned gold and agent rows."""
    if not gold_rows and not agent_rows:
        return 1.0
    if not gold_rows or not agent_rows:
        return 0.0

    used = [False] * len(agent_rows)
    tp = 0
    for g_row in gold_rows:
        for j, a_row in enumerate(agent_rows):
            if not used[j] and _rows_equal(g_row, a_row, rel_tol=rel_tol):
                used[j] = True
                tp += 1
                break

    precision = tp / len(agent_rows)
    recall = tp / len(gold_rows)
    if precision + recall == 0:
        return 0.0
    return round(2 * precision * recall / (precision + recall), 4)


def _find_column_mapping(
    gold_cols: list[list[Any]],
    agent_cols: list[list[Any]],
    *,
    num_rows: int,
    order_sensitive: bool,
    rel_tol: float = 1e-4,
) -> dict[int, int] | None:
    """Find a row-consistent 1-to-1 column mapping via backtracking."""
    num_gold = len(gold_cols)
    num_agent = len(agent_cols)

    candidates: list[list[int]] = []
    for g_idx in range(num_gold):
        cands = [
            a_idx
            for a_idx in range(num_agent)
            if _columns_compatible(gold_cols[g_idx], agent_cols[a_idx], rel_tol=rel_tol)
        ]
        if not cands:
            return None
        candidates.append(cands)

    gold_rows = [[gold_cols[c][r] for c in range(num_gold)] for r in range(num_rows)]
    if not order_sensitive:
        gold_rows.sort(key=lambda row: tuple(_typed_sort_key(v) for v in row))

    used: set[int] = set()
    mapping: dict[int, int] = {}

    def _backtrack(g_idx: int) -> bool:
        if g_idx == num_gold:
            aligned_agent = [
                [agent_cols[mapping[c]][r] for c in range(num_gold)] for r in range(num_rows)
            ]
            if not order_sensitive:
                aligned_agent.sort(key=lambda row: tuple(_typed_sort_key(v) for v in row))
            return all(
                _rows_equal(gr, ar, rel_tol=rel_tol) for gr, ar in zip(gold_rows, aligned_agent)
            )

        for a_idx in candidates[g_idx]:
            if a_idx in used:
                continue
            used.add(a_idx)
            mapping[g_idx] = a_idx
            if _backtrack(g_idx + 1):
                return True
            used.remove(a_idx)
            del mapping[g_idx]
        return False

    return dict(mapping) if _backtrack(0) else None


def format_table_preview(table: pa.Table, max_rows: int = 5) -> str:
    """Format a compact preview of a PyArrow table for failure diagnostics."""
    if table.num_columns == 0:
        return "(empty schema, 0 rows)"
    header = " | ".join(table.column_names)
    if table.num_rows == 0:
        return f"{header}\n(0 rows)"
    columns = [col.to_pylist() for col in table.slice(0, max_rows).columns]
    lines = [header, "-" * len(header)]
    for row in zip(*columns, strict=True):
        lines.append(" | ".join(str(value) for value in row))
    if table.num_rows > max_rows:
        lines.append(f"... ({table.num_rows - max_rows} more rows)")
    return "\n".join(lines)


def _best_effort_soft_f1(gold: pa.Table, agent: pa.Table, rel_tol: float = 1e-4) -> float:
    """Compute positional row-level Soft-F1 when column counts match (for partial-credit diagnostics)."""
    if gold.num_columns != agent.num_columns or gold.num_columns == 0:
        return 0.0
    g_cols = [gold.column(i).to_pylist() for i in range(gold.num_columns)]
    a_cols = [agent.column(i).to_pylist() for i in range(agent.num_columns)]
    g_rows = [[g_cols[c][r] for c in range(gold.num_columns)] for r in range(gold.num_rows)]
    a_rows = [[a_cols[c][r] for c in range(agent.num_columns)] for r in range(agent.num_rows)]
    return _compute_soft_f1(g_rows, a_rows, rel_tol=rel_tol)


def diff_tables(
    gold: pa.Table,
    agent: pa.Table,
    *,
    gold_sql: str | None = None,
    dialect: str = "duckdb",
    allow_extra_columns: bool = True,
    rel_tol: float = 1e-4,
    judge_fn: Callable[[pa.Table, pa.Table, str], tuple[bool, str]] | None = None,
) -> DiffResult:
    """Compare two PyArrow tables using 3-layer semantic canonicalization, alignment, and optional judge."""
    order_sensitive = has_top_level_order_by(gold_sql, dialect=dialect) if gold_sql else False

    def _maybe_judge(reason: str, soft_f1: float = 0.0) -> DiffResult:
        if judge_fn is not None:
            ok, j_reason = judge_fn(gold, agent, reason)
            return DiffResult(
                match=ok,
                reason=f"[Judge] {j_reason}" if ok else f"{reason} | [Judge] {j_reason}",
                order_sensitive=order_sensitive,
                soft_f1=soft_f1,
                judge_used=True,
            )
        return DiffResult(
            match=False,
            reason=reason,
            order_sensitive=order_sensitive,
            soft_f1=soft_f1,
        )

    if gold.num_rows != agent.num_rows:
        return _maybe_judge(
            f"Row count mismatch: expected {gold.num_rows}, got {agent.num_rows}",
            soft_f1=_best_effort_soft_f1(gold, agent, rel_tol=rel_tol),
        )

    if gold.num_rows == 0:
        return DiffResult(
            match=True,
            reason="Both tables are empty (0 rows)",
            order_sensitive=order_sensitive,
            soft_f1=1.0,
        )

    if not allow_extra_columns and agent.num_columns != gold.num_columns:
        return _maybe_judge(
            f"Column count mismatch (strict mode): expected {gold.num_columns}, got {agent.num_columns}"
        )

    if agent.num_columns < gold.num_columns:
        return _maybe_judge(
            f"Too few columns: expected at least {gold.num_columns}, got {agent.num_columns}"
        )

    gold_cols = [gold.column(i).to_pylist() for i in range(gold.num_columns)]
    agent_cols = [agent.column(j).to_pylist() for j in range(agent.num_columns)]

    col_map = _find_column_mapping(
        gold_cols,
        agent_cols,
        num_rows=gold.num_rows,
        order_sensitive=order_sensitive,
        rel_tol=rel_tol,
    )
    if col_map is None:
        return _maybe_judge(
            "No row-consistent column alignment found between gold and agent output",
            soft_f1=_best_effort_soft_f1(gold, agent, rel_tol=rel_tol),
        )

    return DiffResult(
        match=True,
        reason="Exact canonical match",
        order_sensitive=order_sensitive,
        soft_f1=1.0,
        column_mapping=col_map,
    )
