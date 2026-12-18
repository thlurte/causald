"""Example multi-turn agent for testing on DuckDB tpch."""

from __future__ import annotations

from causald.protocol import AgentOutput
from causald.proxy import EvalContext


def solve(question: str, ctx: EvalContext) -> AgentOutput:
    """Multi-turn agent that probes schema, recovers from an initial error, and answers."""
    ctx.run_sql("SHOW TABLES")

    if "nation" in question.lower():
        # Simulate a binder error on first attempt, then self-correct
        ctx.run_sql("SELECT n_name, SUM(l_extendedprice) FROM lineitem GROUP BY n_name")
        sql = (
            "SELECT n.n_name, SUM(l.l_extendedprice) AS total_rev "
            "FROM lineitem l "
            "JOIN orders o ON l.l_orderkey = o.o_orderkey "
            "JOIN customer c ON o.o_custkey = c.c_custkey "
            "JOIN nation n ON c.c_nationkey = n.n_nationkey "
            "GROUP BY n.n_name "
            "ORDER BY total_rev DESC "
            "LIMIT 5"
        )
        ctx.run_sql(sql)
        return AgentOutput(final_sql=sql)

    sql = (
        "SELECT c.c_mktsegment, COUNT(*) AS order_count "
        "FROM orders o "
        "JOIN customer c ON o.o_custkey = c.c_custkey "
        "GROUP BY c.c_mktsegment"
    )
    ctx.run_sql(sql)
    return AgentOutput(final_sql=sql)
