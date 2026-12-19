"""SQL AST guardrails and query classification using sqlglot."""

from __future__ import annotations

import sqlglot
from sqlglot import exp

# AST node types allowed in read-only mode
ALLOWED_STATEMENTS = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
    exp.Describe,
    exp.Show,
    exp.Pragma,
)

# Mutating / unsafe AST node types explicitly blocked
BLOCKED_STATEMENTS = (
    exp.Drop,
    exp.Delete,
    exp.Update,
    exp.Insert,
    exp.Create,
    exp.Alter,
    exp.Copy,
    exp.Command,
)


def is_probe_query(sql: str, parsed: exp.Expression | None = None) -> bool:
    """Detect schema/data probing queries (DESCRIBE, SHOW, INFORMATION_SCHEMA, simple LIMIT <= 10)."""
    upper = sql.strip().upper()
    if upper.startswith(("DESCRIBE", "SHOW", "PRAGMA")):
        return True
    if "INFORMATION_SCHEMA" in upper or "SQLITE_MASTER" in upper:
        return True
    if isinstance(parsed, exp.Select):
        has_joins_or_agg = bool(
            parsed.args.get("joins") or parsed.args.get("group") or parsed.args.get("order")
        )
        if not has_joins_or_agg:
            limit = parsed.args.get("limit")
            if limit and isinstance(limit.expression, exp.Literal):
                try:
                    if int(limit.expression.this) <= 10:
                        return True
                except (ValueError, TypeError):
                    pass
    return False


def check_read_only(
    sql: str,
    dialect: str = "duckdb",
    *,
    fail_closed: bool = False,
) -> str | None:
    """Return a violation reason if SQL is not strictly read-only, else None."""
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except sqlglot.errors.ParseError as exc:
        if fail_closed:
            return f"Unparseable SQL blocked in fail-closed mode: {exc}"
        # Let the database engine report syntax errors naturally
        return None

    for stmt in statements:
        if stmt is None:
            continue
        if isinstance(stmt, BLOCKED_STATEMENTS):
            return f"Blocked mutating/unsafe statement: {type(stmt).__name__}"
        if not isinstance(stmt, ALLOWED_STATEMENTS):
            return f"Disallowed statement type: {type(stmt).__name__}"
        # Recursively check CTEs and subqueries for hidden DML/DDL
        for node in stmt.find_all(*BLOCKED_STATEMENTS):
            return f"Blocked nested mutating/unsafe statement: {type(node).__name__}"
    return None
