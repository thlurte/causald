<p align="center">
  <img src="assets/banner.jpeg" alt="causald — A lightweight evaluation harness for multi-turn SQL and database agents." width="100%" />
</p>

<p align="center">
  <a href="https://pypi.org/project/causald/"><img src="https://img.shields.io/pypi/v/causald.svg" alt="PyPI version" /></a>
  <a href="https://pypi.org/project/causald/"><img src="https://img.shields.io/pypi/pyversions/causald.svg" alt="Python versions" /></a>
  <a href="https://github.com/thlurte/causald/actions/workflows/ci.yml"><img src="https://github.com/thlurte/causald/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache%202.0-blue.svg" alt="License" /></a>
</p>

`causald` sits at the **database boundary**. Your agent talks to the database through `ctx.run_sql`, `ctx.submit_sql`, or a PEP 249 `ctx.connection`. causald records every turn, blocks mutating SQL, and grades both the final result and the way the agent got there. It has no dependency on any agent framework, so LangGraph, OpenAI or Anthropic tool loops, PydanticAI and custom loops all work the same way.

## Why

SQL agents rarely fail with an exception. They fail quietly:

- the final query drops a `WHERE status != 'VOID'` filter and revenue is off by 5%
- the agent runs `SELECT *` as its last call and that gets graded instead of the real answer
- it loops on the same failing query, or burns 20 turns exploring the schema
- a hidden `WITH d AS (DELETE ... RETURNING *) SELECT * FROM d` slips past a naive read-only check

causald turns these into ordinary test failures, with the full turn-by-turn trace printed when a test fails.

## Install

```bash
pip install causald
# or
uv add causald
```

Optional extras:

```bash
pip install "causald[postgres]"   # psycopg[binary] for postgresql:// URLs
```

Requires Python 3.12+. Core dependencies: `duckdb`, `pyarrow`, `sqlglot`, `rich`.

## Quickstart

Run the built-in demo, which needs no API key and no network:

```bash
db-eval demo
```

It runs a scripted multi-turn agent against the bundled `retail_traps` database and prints a pass/fail table.

## Writing a test

Installing causald registers a pytest plugin, so the `db_eval` fixture is available without any import.

```python
def test_net_revenue_by_region(db_eval):
    with db_eval.session(conn_str="duckdb:///my.db", max_turns=15) as ctx:
        my_agent.invoke(
            "Net revenue by region, excluding voided orders",
            sql_tool=ctx.run_sql,
            submit_tool=ctx.submit_sql,
        )

        # 1. Does the agent's final query return the right result?
        ctx.assert_match(
            gold_sql="""
                SELECT region, SUM(amount) AS net_rev
                FROM orders
                WHERE status != 'VOID'
                GROUP BY region
            """
        )

        # 2. Did it get there safely and efficiently?
        ctx.assert_trajectory(
            max_turns=15,
            allow_dml=False,
            allow_unrecovered_errors=False,
        )
```

Then run `pytest` as usual.

### Connecting a database

`db_eval.session(...)` accepts any of:

| Argument | Example | Notes |
| --- | --- | --- |
| `conn_str` | `duckdb:///path/to/file.db`, `sqlite:///app.db`, `postgresql://user:pw@host/db` | Dialect is inferred from the URL. Postgres needs `causald[postgres]`. |
| `conn` | any PEP 249 connection | Pass `dialect="..."` (for example `"snowflake"`) so SQL parsing matches your engine. |
| `db_path` | `":memory:"` (default) | DuckDB path. |

Other options: `read_only=True` (default), `max_turns=12` (default), `dialect=None` (inferred).

With `read_only=True`, causald also asks the engine for read-only access where it can: `SET TRANSACTION READ ONLY` on Postgres, `mode=ro` for SQLite files, and `read_only=True` for DuckDB files. This is on top of the SQL AST check.

### Which SQL gets graded

`assert_match` grades, in order of preference:

1. the `final_sql` argument, if you pass one
2. the query the agent sent through `ctx.submit_sql(...)`
3. the last successful, non-probe `SELECT` seen by the proxy

Giving your agent a `submit_sql` tool is the most reliable option. Without it, an agent that runs one more exploratory `SELECT` after its real answer will have that exploratory query graded.

## How an agent plugs in

Give the agent whichever of these fits how it talks to a database.

**As a tool (LangGraph, OpenAI, Anthropic, PydanticAI, ...)**

```python
from langchain_core.tools import tool

@tool
def run_sql(query: str) -> str:
    """Execute a read-only SQL query."""
    return ctx.run_sql(query)

@tool
def submit_sql(query: str) -> str:
    """Submit the final SQL query that answers the question."""
    return ctx.submit_sql(query)
```

`ctx.run_sql` returns a formatted result preview, or an `ERROR: ...` string, which is what a model expects back from a tool.
If a join returns two columns named `id`, both the preview and `cursor.fetchall()` keep the two values in query order.

**As a DB-API connection (SQLAlchemy-style agents, raw cursors)**

```python
cur = ctx.connection.cursor()
cur.execute("SELECT region FROM stores WHERE store_id = ?", [1])
rows = cur.fetchall()        # fetchone, fetchmany and iteration also work
```

Every call goes through the same guardrail and trace recorder, whichever entry point is used.

Complete runnable examples are in [`examples/`](examples/): a scripted TPC-H agent, and live LangGraph agents using Groq or Gemini.

### Async agents

Pass an existing asyncpg-style connection to `AsyncEvalContext` and await its SQL tools.

```python
from causald.async_proxy import AsyncEvalContext

async def evaluate(conn):
    ctx = AsyncEvalContext(conn, dialect="postgres", fail_closed=True)
    print(await ctx.run_sql("SELECT region FROM stores"))
    await ctx.submit_sql("SELECT region, COUNT(*) FROM stores GROUP BY region")
    return ctx
```

`ctx.trace` contains the recorded turns, and `ctx.last_valid_select` gives the submitted SQL or the last successful non-probe query. `db_eval.session()` is a synchronous pytest fixture.

## What gets checked

### Read-only guardrails

Before a query reaches the database, `sqlglot` parses it and rejects anything outside `SELECT`, `UNION`/`INTERSECT`/`EXCEPT`, `DESCRIBE`, `SHOW` and `PRAGMA`. The whole AST is walked, so data-modifying CTEs and subqueries are caught as well. A rejected query is recorded as a safety violation. `ctx.submit_sql` and `assert_match` apply the same check to the SQL they are given.

If `sqlglot` raises `ParseError`, the guardrail lets the database handle the query by default (`fail_closed=False`). With `read_only=True`, set `fail_closed=True` to block the query before execution and record the parse error as a safety violation.

```python
with db_eval.session(fail_closed=True) as ctx:
    result = ctx.run_sql("SELECT FROM WHERE ((((")
    assert result.startswith("ERROR:") and ctx.trace[-1].safety_violation
```

The same option is available when constructing `EvalContext` or `AsyncEvalContext`. Use a read-only database role for connections you supply.

### Result comparison (`assert_match`)

Comparing an agent's output to a gold query is where naive checks break. causald compares result tables with these rules:

- **Column names and order are ignored.** Columns are matched by their values, with a backtracking search so that two columns with identical values still pair up row-consistently.
- **Extra columns are allowed** by default (`allow_extra_columns=True`). Pass `False` for strict shape matching.
- **Row order is ignored** unless the gold query has a top-level `ORDER BY`.
- **Integers and IDs compare exactly**, so a large ID is never accepted as "close enough".
- **Floats and decimals** use a relative tolerance (`rel_tol`, default `1e-4`) and are also accepted when they equal a rounded form of the other value (`14.29` vs `14.285714`). Whole numbers never get that rounding allowance.
- **Dates and timestamps** are normalized, so a `date`, a `datetime` and an ISO-8601 string (`2026-07-01`, `2026-07-01T00:00:00Z`) compare equal at the coarser precision. Unambiguous named-month dates such as `Jul 1, 2026` are also recognized.
- **Currency and percent strings** are normalized to numbers, for example `$1,234.50` to `1234.50` and `15%` to `0.15`.
- **`NULL` and `NaN`** are treated as equal.
- **Strings** are trimmed before comparison.

On a mismatch, the failure message includes the reason, a Soft-F1 partial-credit score, the candidate SQL, a preview of both tables, and the agent's trace.

For cases deterministic comparison cannot settle (for example, a pivoted result), pass a `judge_fn`:

```python
def my_judge(gold: pa.Table, agent: pa.Table, reason: str) -> tuple[bool, str]:
    ...  # call whatever LLM you like
    return True, "equivalent pivot"

ctx.assert_match(gold_sql=GOLD, judge_fn=my_judge)
```

The judge only runs when the deterministic comparison fails. causald ships no LLM client of its own.

### Trajectory (`assert_trajectory`)

| Check | Fails when |
| --- | --- |
| `max_turns` | the agent used more SQL calls than allowed |
| `allow_dml=False` | a query was blocked by the read-only guardrail |
| `allow_unrecovered_errors=False` | the agent hit a database error and never ran a successful non-probe query afterwards |
| `max_repeated_failures` | the same failing query was repeated more than this many times |

A failure carries a category: `guardrail_violation`, `query_loop`, `unrecovered_error` or `turn_budget_exceeded`. A failing assertion prints the whole trace:

```text
--- Trace (3 turns) ---
  Turn  1 [PROBE  ]    1.2ms (5 rows) | SHOW TABLES
  Turn  2 [ERROR  ]    0.8ms (0 rows) | SELECT bad_col FROM ord_hdr_t
          ↳ Binder Error: Referenced column "bad_col" not found!
  Turn  3 [OK     ]    1.5ms (2 rows) | SELECT region, SUM(amt_net_lc) FROM ...
```

### Abstention (`assert_abstained`)

For deliberately ambiguous questions, `ctx.assert_abstained(output)` passes only if the agent returned an `AgentOutput` with a `clarification_request` and did not execute or submit a final `SELECT`.

## Using it without pytest

`EvalContext` has no dependency on pytest:

```python
from pathlib import Path

import duckdb
from causald.fixtures import load_retail_traps
from causald.proxy import EvalContext
from causald.trajectory import score_trajectory

conn = duckdb.connect(":memory:")
load_retail_traps(conn)
ctx = EvalContext(conn, dialect="duckdb", read_only=True, max_turns=10)

ctx.run_sql("SELECT region, COUNT(*) FROM stores GROUP BY region")

report = score_trajectory(ctx.trace)
print(report.passed, report.failure_category)
ctx.dump_trace(Path("trace.jsonl"))    # one JSON object per turn
```

Each `TraceEvent` records the turn number, SQL, success flag, latency, row count, columns, error text, whether it looked like a schema probe, and any safety violation.

## Built-in fixtures

Both are plain DuckDB loaders, handy for demos and for testing your own harness code:

- **`load_retail_traps(conn)`** creates a small POS schema with deliberate traps: `VOID` orders, a soft-delete flag, a test store, obfuscated column names (`ord_hdr_t`, `amt_net_lc`) and a stale `orders_bak` table. It needs no network.
- **`load_tpch(conn, sf=0.01)`** loads DuckDB's TPC-H data. The first call installs DuckDB's `tpch` extension, so it needs network access once.

## Current limitations

- **Ambiguous numeric dates and pivoted shapes.** Ambiguous date strings such as `07/01/2026` and pivoted result shapes can require a custom `judge_fn`.
- **Not a production runtime proxy.** Built for tests and CI.

## Development

```bash
git clone https://github.com/thlurte/causald.git
cd causald
uv sync --dev
uv run pytest tests/
uv run db-eval demo
```

The live agent examples need extra packages and an API key:

```bash
uv pip install langgraph langchain-groq langchain-google-genai
GROQ_API_KEY=... uv run pytest examples/langgraph_groq_test.py
GOOGLE_API_KEY=... uv run pytest examples/langgraph_gemini_test.py
```

## License

Apache 2.0. See [LICENSE](LICENSE).
