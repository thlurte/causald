# Contributing to causald

Thanks for your interest in contributing to `causald`!

## Guiding Principles

Before opening a PR, keep these design constraints in mind:

1. **Zero LLM/agent framework lock-in in core**: Do not add dependencies on LangChain, LangGraph, OpenAI, Anthropic, or SaaS SDKs to `[project.dependencies]` in `pyproject.toml`. Framework integrations belong in `examples/`.
2. **Optional database drivers only**: Keep core lightweight (`duckdb`, `pyarrow`, `sqlglot`, `rich`, `pytest`). Warehouse/database drivers belong under `[project.optional-dependencies]` (e.g., `causald[postgres]`, `causald[bigquery]`).
3. **Deterministic first**: Prefer deterministic AST, trajectory, and canonical result checks over heuristic or LLM-only grading. Never silently weaken correctness checks (no false positives).
4. **Honest docs**: Update `README.md` whenever behavior, flags, or limitations change.

## Local Setup

Requires **Python 3.12+** and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/thlurte/causald.git
cd causald
uv sync --dev
```

## Running Tests & Demo

Run the offline unit test suite (zero network, zero API keys):

```bash
uv run pytest tests/
```

Run the built-in multi-turn demo:

```bash
uv run db-eval demo
```

Optional live agent examples (require extra packages and API keys):

```bash
uv pip install langgraph langchain-groq langchain-google-genai
GROQ_API_KEY=... uv run pytest examples/langgraph_groq_test.py
GOOGLE_API_KEY=... uv run pytest examples/langgraph_gemini_test.py
```

## Project Layout

```text
src/causald/
├── protocol.py       # AgentFn, AgentOutput, TraceEvent
├── guardrails.py     # Recursive sqlglot read-only AST checks & probe detection
├── db.py             # PEP 249 connection opening, Arrow execution, get_schema()
├── proxy.py          # EvalContext, run_sql(), submit_sql(), PEP 249 wrappers
├── async_proxy.py    # AsyncEvalContext, async SQL tools and traces
├── diff.py           # Canonical result diffing, Soft-F1, optional judge_fn hook
├── trajectory.py     # Multi-turn trajectory scorer, failure categories, format_trace()
├── pytest_plugin.py  # `db_eval` fixture & assertions
├── fixtures.py       # Built-in retail_traps & tpch loaders
├── utils.py          # Shared helpers (Timer)
└── cli.py            # `db-eval demo` entrypoint
tests/
├── test_core.py      # Guardrails, proxy, PEP 249, trajectory, pytest plugin tests
├── test_async.py     # Async context and guardrails
└── test_diff.py      # Result canonicalization, alignment, Soft-F1, judge hook tests
```

## Pull Request Checklist

- [ ] Target the **`staging`** branch for all feature/fix PRs (`main` is reserved for releases).
- [ ] Reference the relevant GitHub issue (e.g., `Closes #7`) if applicable.
- [ ] Add unit tests in `tests/` covering new behavior and edge cases (especially for `diff.py` and `guardrails.py`).
- [ ] Confirm `uv run pytest tests/` and `uv run db-eval demo` pass cleanly.
- [ ] Keep commits focused and use conventional commit prefixes (`feat:`, `fix:`, `docs:`, `test:`, `ci:`, `chore:`).
- [ ] Never commit API keys, credentials, or large binary fixtures.

## Reporting Bugs

When opening a bug report—especially for SQL diffing or dialect guardrails—please include:
- The SQL dialect (`duckdb`, `postgres`, `sqlite`, `bigquery`, `snowflake`, etc.)
- The minimal `gold_sql` and `candidate_sql` (or small Arrow tables) that reproduce the issue
- Expected vs. actual result
