# Production Readiness TODO (`causald`)

What needs to be built/hardened before senior engineers will trust `causald` in real CI pipelines.

---

## 1. Database Boundary, Safety & Sandboxing (`proxy.py`, `guardrails.py`, `db.py`)
- [ ] **Fix recursive read-only AST checks**: Inspect the full AST (`stmt.find_all(...)`) instead of only top-level nodes so data-modifying CTEs (`WITH d AS (DELETE ... RETURNING *) SELECT * FROM d`) and subqueries cannot bypass `check_read_only()`.
- [ ] **Enforce DB-level read-only & rollback sandboxing**: Pair AST checks with real engine isolation (`SET TRANSACTION READ ONLY` + `BEGIN ... ROLLBACK` in Postgres, `mode=ro` in SQLite, `read_only=True` in DuckDB) so staging databases can never be mutated—even on parse failures or stored procedures.
- [ ] **Query timeouts & cost guardrails**: Add per-query timeouts (Postgres `statement_timeout`, DuckDB/SQLite interrupt) and optional AST/plan checks for unbounded `SELECT *` without `LIMIT` or cross-join explosions.
- [ ] **Wire `conn_str` & dialect auto-detection into `db_eval.session()`**: Use `db.open_connection()` directly in `pytest_plugin.py` so Postgres, SQLite, and DuckDB connection strings work out of the box.
- [ ] **Complete PEP 249 + SQLAlchemy compatibility**: Support parameterized queries (`execute(sql, params)`), `fetchmany()`, `__iter__`, context managers (`with conn.cursor()`), `commit()`/`rollback()`, and a SQLAlchemy `creator` helper.
- [ ] **Async agent & driver support**: Add `AsyncEvalContext` (`async def run_sql()`) for `asyncpg` and async LangGraph / PydanticAI agents.

## 2. 4-Layer Result Comparison & Hybrid Grading (`diff.py`)
- [ ] **Layer 1 — Type-aware semantic canonicalization**:
  - [ ] **Temporal unification**: Normalize native `date`/`datetime`/`Timestamp` and date-like strings (`YYYY-MM-DD`, ISO-8601, `YYYY-MM-DD HH:MM:SS.ffffff`) to UTC at the coarser granularity of the two sides.
  - [ ] **Smart numeric equivalence**: Keep integers/IDs **exact** (avoid the Spider 2.0 large-integer `rel_tol` false-positive trap); handle `Decimal` vs `float` and rounding-aware float checks (`ROUND(x, d)` vs unrounded); optionally normalize currency/commas/`%` and flag `100x` percentage scale differences.
  - [ ] **Null & string unification**: Unify `None`/`NaN`/`NaT` → `NULL` and strip whitespace (optional case-folding).
- [ ] **Layer 2 — Relation-level alignment**:
  - [ ] **Typed sorting (no `str(x)` keys)**: Sort rows by `(is_null, type_rank, typed_value)` so numeric/temporal values never mis-order lexicographically.
  - [ ] **Row-consistent column alignment**: Replace greedy 1-to-1 column signature matching with backtracking verified against joint row tuples (with configurable superset/extra-column tolerance).
  - [ ] **Bipartite matching / Soft-F1**: Add Hungarian-algorithm row alignment for fuzzy unordered tables to produce both a match decision and a continuous `0.0–1.0` Soft-F1 score.
  - [ ] **Tie-aware `ORDER BY`**: Respect `ORDER BY` when present in `gold_sql` while treating equal sort-key rows as unordered tie-groups.
  - [ ] **Readable row-level diffs on failure**: Render a compact side-by-side diff (missing/extra rows, mismatched cells, gold SQL vs. candidate SQL) when `assert_match()` fails.
- [ ] **Layer 3 — Cascading FLEX-style LLM judge hook (only on Layer 1–2 failures)**:
  - [ ] Add a pluggable `judge_fn` (zero LLM SDK dependencies in core) that receives question + schema + **both SQL queries** + compact table previews + Layer 1–2 failure reason to handle wide-vs-long pivots, scale differences, prose faithfulness, and clarification quality.
- [ ] **Layer 4 — False-positive guard (Test-Suite multi-snapshot replay)**:
  - [ ] Re-execute final agent SQL and `gold_sql` against 1–2 perturbed in-memory DB snapshots (extra `VOID` rows, `NULL` join keys, boundary dates) at zero extra LLM cost to catch coincidental matches.

## 3. Multi-Turn Trajectory & Causal Diagnostics (`trajectory.py`, `protocol.py`)
- [ ] **Causal failure taxonomy**: Classify failures into actionable buckets (`schema_linking_error`, `dialect_syntax_error`, `guardrail_violation`, `query_loop`, `unrecovered_error`, `semantic_mismatch`, `failed_abstention`).
- [ ] **Clarification / abstention assertions**: Add `ctx.assert_abstained()` to `PytestEvalSession` for ambiguous-prompt tests.
- [ ] **Optional token & cost hooks**: Allow agents to attach token/model metadata to turns so CI tracks token bloat alongside turn count.
- [ ] **Auto-dump traces on test failure**: Add `--causald-trace-dir` pytest option to persist JSONL traces for failed cases automatically.

## 4. CI Regression Diffing & Developer UX (`pytest_plugin.py`, `cli.py`)
- [ ] **Pytest JSONL report export**: Add `--causald-report=results.jsonl` and a concise `pytest` terminal summary table (pass rate, turns, recovery rate, safety violations).
- [ ] **`db-eval diff base.jsonl head.jsonl`**: Compare two CI runs (e.g., `main` vs. PR) to flag pass/fail regressions, turn-count regressions, and latency spikes—with Markdown output for GitHub PR comments and non-zero exit on regression.
- [ ] **Production log-to-eval synthesis**: Add a utility to turn failed production agent traces or warehouse query logs into anonymized `pytest` regression cases.

## 5. Packaging, Testing & Adoption (`tests/`, `examples/`, CI)
- [ ] **Real integration test suite**: Add Postgres integration tests (via Docker / `testcontainers`), edge-case diff tests (`Decimal`, timestamps, ties, NULLs, CTE DML bypass attempts), and lock `uv.lock` cleanly.
- [ ] **Copy-paste agent examples**: Add minimal working examples in `examples/` for raw OpenAI/Anthropic tool loops, LangGraph, and SQLAlchemy.
- [ ] **Repo hygiene & GitHub Actions CI**: Add `ruff` + `mypy`/`pyright` + `pytest` workflow, strict typing (`py.typed`), and a complete `README.md` with quickstart, architecture, and CI setup.
