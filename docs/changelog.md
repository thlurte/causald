# Changelog

All notable changes to `causald` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-19

### Added
- **Fail-closed SQL guardrails (#1, PR #4):** Added `fail_closed: bool = False` to `check_read_only()`, `EvalContext`, `PytestEvalSession`, and `db_eval.session(...)`. When `True`, `sqlglot.errors.ParseError` returns a safety violation instead of failing open.
- **Currency, percent, and named-month date normalization (#2, PR #5):** `diff_tables()` now normalizes currency strings (`$1,234.50`, `€99.99`, `£10.00`, etc.), percent strings (`15%` → `0.15`), and unambiguous named-month date formats (`Jul 1, 2026`, `15 August 2026`) in both value comparison and column sorting.
- **Async evaluation context (#3, PR #6):** Added `AsyncEvalContext` in `causald.async_proxy` supporting `asyncpg`-style `await conn.fetch(...)` connections (with a fallback to sync PEP 249 via `execute_to_arrow()`), `await run_sql(...)`, `await submit_sql(...)`, `last_valid_select`, `trace`, and `dump_trace()`.

### Changed
- Added unit tests for fail-closed guardrails (`tests/test_core.py`), formatted number/date normalization (`tests/test_diff.py`), and async context (`tests/test_async.py`).

## [0.1.0] - 2026-12-19

### Added
- Initial public release of `causald` on PyPI.
- Read-only SQL AST guardrails using `sqlglot` (`check_read_only`, `is_probe_query`).
- Synchronous `EvalContext` and PEP 249 connection/cursor proxies (`run_sql`, `submit_sql`, `dump_trace`).
- Canonical result comparison (`diff_tables`) with column/row order invariance, exact integer/ID comparison, rounding-aware float tolerance, ISO-8601 temporal unification, Soft-F1 partial credit, and optional `judge_fn` hook.
- Deterministic trajectory scoring (`score_trajectory`) and failure categories (`guardrail_violation`, `query_loop`, `unrecovered_error`, `turn_budget_exceeded`).
- Pytest plugin (`db_eval` fixture) with `assert_match`, `assert_trajectory`, and `assert_abstained`.
- Built-in DuckDB fixtures (`retail_traps`, `tpch`) and `db-eval demo` CLI.
- GitHub Actions CI and PyPI Trusted Publishing workflows, plus MkDocs Material docs setup.
