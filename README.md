# causald

Zero-SaaS, framework-agnostic, multi-turn evaluation harness for database querying agents.

`causald` sits at the **database boundary** (`ctx.run_sql`, `ctx.submit_sql`, and PEP 249 `ctx.connection`) so you can test **any** agent (LangGraph, OpenAI, Anthropic, PydanticAI, or custom loops) in `pytest` without rewriting it or adding framework dependencies.

## Quickstart

```bash
uv add causald
```

Run the zero-config multi-turn demo:

```bash
uv run db-eval demo
```

## Pytest Usage

```python
def test_net_revenue_by_region(db_eval):
    with db_eval.session(conn_str="duckdb:///:memory:", max_turns=15) as ctx:
        # Pass ctx.run_sql (and optionally ctx.submit_sql) into any agent
        my_agent.invoke(
            "Net revenue by region excluding voided orders",
            sql_tool=ctx.run_sql,
            submit_tool=ctx.submit_sql,
        )
        ctx.assert_match(gold_sql=GOLD_SQL)
        ctx.assert_trajectory(max_turns=15, allow_dml=False, allow_unrecovered_errors=False)
```

For Postgres, install the optional extra:

```bash
uv add "causald[postgres]"
```

## Modules

| Module | Responsibility |
| --- | --- |
| `causald.protocol` | `AgentFn`, `AgentOutput`, `TraceEvent` contracts |
| `causald.guardrails` | Recursive `sqlglot` read-only AST checks & probe classification |
| `causald.db` | PEP 249 connection opening, Arrow execution, dialect-aware `get_schema()` |
| `causald.proxy` | `EvalContext`, `run_sql()`, `submit_sql()`, PEP 249 `_ProxyConnection`/`_ProxyCursor` |
| `causald.diff` | 4-layer canonical `PyArrow` + `sqlglot` diff engine (temporal, exact-int, rounding-aware floats, backtracking columns, Soft-F1, optional `judge_fn`) |
| `causald.trajectory` | Multi-turn trajectory scorer & causal failure taxonomy |
| `causald.pytest_plugin` | `db_eval` fixture (`assert_match`, `assert_trajectory`, `assert_abstained`) |
| `causald.fixtures` | Built-in `retail_traps` (zero-network) and `tpch` (optional DuckDB extension) fixtures |
| `causald.cli` | `db-eval demo` quickstart CLI |

## Development

```bash
uv run pytest tests/
```
