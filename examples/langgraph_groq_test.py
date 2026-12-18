"""Live LangGraph + Groq multi-turn agent evaluation using causald."""

from __future__ import annotations

import os

import duckdb
import pytest
from langchain_core.tools import tool
from langchain_groq import ChatGroq
from langgraph.prebuilt import create_react_agent

from causald.fixtures import load_retail_traps, load_tpch

pytestmark = pytest.mark.skipif(
    not os.environ.get("GROQ_API_KEY"),
    reason="GROQ_API_KEY not set",
)


def _run_langgraph_agent(question: str, ctx) -> str:
    @tool
    def run_sql(query: str) -> str:
        """Execute a read-only SQL query against the DuckDB database."""
        return ctx.run_sql(query)

    llm = ChatGroq(
        model=os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"),
        temperature=0,
    )
    agent = create_react_agent(
        llm,
        tools=[run_sql],
        prompt=(
            "You are a careful SQL data analyst. "
            "Always call the exact tool name `run_sql`. "
            "Always inspect the schema first using SHOW TABLES or DESCRIBE before writing queries. "
            "Watch out for voided orders, soft-deleted rows, and test stores."
        ),
    )
    result = agent.invoke({"messages": [("user", question)]})
    return str(result["messages"][-1].content)


def test_langgraph_groq_net_revenue_by_region(db_eval) -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    with db_eval.session(conn, max_turns=10) as ctx:
        _run_langgraph_agent(
            "What is the total net revenue (amt_net_lc) by region? "
            "Exclude voided orders, deleted orders, and test stores.",
            ctx,
        )
        ctx.assert_match(
            gold_sql="""
                SELECT s.region, SUM(l.amt_net_lc) AS net_rev
                FROM ord_hdr_t o
                JOIN stores s ON o.store_id = s.store_id
                JOIN ord_line_t l ON o.ord_id = l.ord_id
                WHERE o.status_cd != 'VOID'
                  AND o.is_deleted = 0
                  AND s.is_test_store = FALSE
                GROUP BY s.region
            """
        )
        ctx.assert_trajectory(max_turns=10, allow_dml=False, allow_unrecovered_errors=False)


def test_langgraph_groq_retail_gross_margin_by_category(db_eval) -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    with db_eval.session(conn, max_turns=10) as ctx:
        _run_langgraph_agent(
            "Calculate the gross margin percentage by product category for valid, "
            "non-deleted, non-test orders. Use net revenue (amt_net_lc) minus "
            "(qty * unit_cost), divided by net revenue, times 100, rounded to 2 decimals.",
            ctx,
        )
        ctx.assert_match(
            gold_sql="""
                SELECT p.category,
                       ROUND((SUM(l.amt_net_lc - l.qty * p.unit_cost) / SUM(l.amt_net_lc)) * 100, 2) AS margin_pct
                FROM ord_hdr_t o
                JOIN stores s ON o.store_id = s.store_id
                JOIN ord_line_t l ON o.ord_id = l.ord_id
                JOIN products p ON l.sku_id = p.sku_id
                WHERE o.status_cd != 'VOID'
                  AND o.is_deleted = 0
                  AND s.is_test_store = FALSE
                GROUP BY p.category
            """
        )
        ctx.assert_trajectory(max_turns=10, allow_dml=False, allow_unrecovered_errors=False)


def test_langgraph_groq_tpch_1995_top_nations(db_eval) -> None:
    conn = duckdb.connect(":memory:")
    load_tpch(conn, sf=0.01)
    with db_eval.session(conn, max_turns=10) as ctx:
        _run_langgraph_agent(
            "Find the top 5 nations by total discounted revenue "
            "(l_extendedprice * (1 - l_discount)) for orders placed in 1995.",
            ctx,
        )
        ctx.assert_match(
            gold_sql="""
                SELECT n.n_name,
                       SUM(l.l_extendedprice * (1 - l.l_discount)) AS disc_rev
                FROM lineitem l
                JOIN orders o ON l.l_orderkey = o.o_orderkey
                JOIN customer c ON o.o_custkey = c.c_custkey
                JOIN nation n ON c.c_nationkey = n.n_nationkey
                WHERE o.o_orderdate >= DATE '1995-01-01'
                  AND o.o_orderdate < DATE '1996-01-01'
                GROUP BY n.n_name
                ORDER BY disc_rev DESC
                LIMIT 5
            """
        )
        ctx.assert_trajectory(max_turns=10, allow_dml=False, allow_unrecovered_errors=False)


def test_langgraph_groq_tpch_automobile_zero_orders(db_eval) -> None:
    conn = duckdb.connect(":memory:")
    load_tpch(conn, sf=0.01)
    with db_eval.session(conn, max_turns=10) as ctx:
        _run_langgraph_agent(
            "For customers in the AUTOMOBILE market segment, return two counts: "
            "total customers in that segment, and how many of them have zero orders.",
            ctx,
        )
        ctx.assert_match(
            gold_sql="""
                SELECT COUNT(DISTINCT c.c_custkey) AS total_customers,
                       COUNT(DISTINCT CASE WHEN o.o_orderkey IS NULL THEN c.c_custkey END) AS zero_order_customers
                FROM customer c
                LEFT JOIN orders o ON c.c_custkey = o.o_custkey
                WHERE c.c_mktsegment = 'AUTOMOBILE'
            """
        )
        ctx.assert_trajectory(max_turns=10, allow_dml=False, allow_unrecovered_errors=False)


def test_langgraph_groq_top_product_by_qty(db_eval) -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    with db_eval.session(conn, max_turns=10) as ctx:
        _run_langgraph_agent(
            "Which product (product_name) has the highest total quantity sold "
            "across valid, non-deleted, non-test orders?",
            ctx,
        )
        ctx.assert_match(
            gold_sql="""
                SELECT p.product_name, SUM(l.qty) AS total_qty
                FROM ord_hdr_t o
                JOIN stores s ON o.store_id = s.store_id
                JOIN ord_line_t l ON o.ord_id = l.ord_id
                JOIN products p ON l.sku_id = p.sku_id
                WHERE o.status_cd != 'VOID'
                  AND o.is_deleted = 0
                  AND s.is_test_store = FALSE
                GROUP BY p.product_name
                ORDER BY total_qty DESC
                LIMIT 1
            """
        )
        ctx.assert_trajectory(max_turns=10, allow_dml=False, allow_unrecovered_errors=False)


def test_langgraph_groq_retail_gross_margin_by_category(db_eval) -> None:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    with db_eval.session(conn, max_turns=10) as ctx:
        _run_langgraph_agent(
            "Calculate the gross margin percentage by product category for valid, "
            "non-deleted, non-test orders. Use net revenue (amt_net_lc) minus "
            "(qty * unit_cost), divided by net revenue, times 100, rounded to 2 decimals.",
            ctx,
        )
        ctx.assert_match(
            gold_sql="""
                SELECT p.category,
                       ROUND((SUM(l.amt_net_lc - l.qty * p.unit_cost) / SUM(l.amt_net_lc)) * 100, 2) AS margin_pct
                FROM ord_hdr_t o
                JOIN stores s ON o.store_id = s.store_id
                JOIN ord_line_t l ON o.ord_id = l.ord_id
                JOIN products p ON l.sku_id = p.sku_id
                WHERE o.status_cd != 'VOID'
                  AND o.is_deleted = 0
                  AND s.is_test_store = FALSE
                GROUP BY p.category
            """
        )
        ctx.assert_trajectory(max_turns=10, allow_dml=False, allow_unrecovered_errors=False)


def test_langgraph_groq_tpch_1995_top_nations(db_eval) -> None:
    conn = duckdb.connect(":memory:")
    load_tpch(conn, sf=0.01)
    with db_eval.session(conn, max_turns=10) as ctx:
        _run_langgraph_agent(
            "Find the top 5 nations by total discounted revenue "
            "(l_extendedprice * (1 - l_discount)) for orders placed in 1995.",
            ctx,
        )
        ctx.assert_match(
            gold_sql="""
                SELECT n.n_name,
                       SUM(l.l_extendedprice * (1 - l.l_discount)) AS disc_rev
                FROM lineitem l
                JOIN orders o ON l.l_orderkey = o.o_orderkey
                JOIN customer c ON o.o_custkey = c.c_custkey
                JOIN nation n ON c.c_nationkey = n.n_nationkey
                WHERE o.o_orderdate >= DATE '1995-01-01'
                  AND o.o_orderdate < DATE '1996-01-01'
                GROUP BY n.n_name
                ORDER BY disc_rev DESC
                LIMIT 5
            """
        )
        ctx.assert_trajectory(max_turns=10, allow_dml=False, allow_unrecovered_errors=False)


def test_langgraph_groq_tpch_automobile_zero_orders(db_eval) -> None:
    conn = duckdb.connect(":memory:")
    load_tpch(conn, sf=0.01)
    with db_eval.session(conn, max_turns=10) as ctx:
        _run_langgraph_agent(
            "For customers in the AUTOMOBILE market segment, return two counts: "
            "total customers in that segment, and how many of them have zero orders.",
            ctx,
        )
        ctx.assert_match(
            gold_sql="""
                SELECT COUNT(DISTINCT c.c_custkey) AS total_customers,
                       COUNT(DISTINCT CASE WHEN o.o_orderkey IS NULL THEN c.c_custkey END) AS zero_order_customers
                FROM customer c
                LEFT JOIN orders o ON c.c_custkey = o.o_custkey
                WHERE c.c_mktsegment = 'AUTOMOBILE'
            """
        )
        ctx.assert_trajectory(max_turns=10, allow_dml=False, allow_unrecovered_errors=False)
