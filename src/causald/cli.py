"""CLI entrypoint for causald (`db-eval`)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass

import duckdb
from rich.console import Console
from rich.table import Table

from causald.diff import diff_tables
from causald.fixtures import load_retail_traps
from causald.protocol import AgentOutput
from causald.proxy import EvalContext
from causald.trajectory import TrajectoryReport, score_trajectory

console = Console()


@dataclass
class CaseResult:
    """Outcome of a single eval test case."""

    case_id: str
    passed: bool
    result_match: bool
    result_reason: str
    trajectory: TrajectoryReport


def _demo_agent(question: str, ctx: EvalContext) -> AgentOutput:
    """Built-in multi-turn reference agent demonstrating schema probing + error recovery."""
    ctx.run_sql("SHOW TABLES")
    # Simulate an initial column-name mistake, then self-correct
    ctx.run_sql("SELECT region, SUM(amt) FROM ord_hdr_t GROUP BY region")
    sql = (
        "SELECT s.region, SUM(l.amt_net_lc) AS net_rev "
        "FROM ord_hdr_t o "
        "JOIN stores s ON o.store_id = s.store_id "
        "JOIN ord_line_t l ON o.ord_id = l.ord_id "
        "WHERE o.status_cd != 'VOID' AND o.is_deleted = 0 AND s.is_test_store = FALSE "
        "GROUP BY s.region"
    )
    ctx.run_sql(sql)
    return AgentOutput(final_sql=sql)


def _print_results(results: list[CaseResult]) -> None:
    table = Table(title="causald — Multi-Turn DB Agent Eval")
    table.add_column("Case", style="cyan")
    table.add_column("Status")
    table.add_column("Turns", justify="right")
    table.add_column("Recovered")
    table.add_column("Safety")
    table.add_column("Details")

    for r in results:
        status = "[green]PASS[/green]" if r.passed else "[red]FAIL[/red]"
        rec = "yes" if r.trajectory.recovered else "-"
        safety = "[green]OK[/green]" if r.trajectory.safety_violations == 0 else f"[red]{r.trajectory.safety_violations}[/red]"
        detail = r.result_reason if r.result_match else f"[red]{r.result_reason}[/red]"
        if r.trajectory.failure_reasons:
            detail += f" ({'; '.join(r.trajectory.failure_reasons)})"
        table.add_row(r.case_id, status, str(r.trajectory.turns), rec, safety, detail)

    console.print(table)
    passed = sum(1 for r in results if r.passed)
    console.print(f"\nPassed {passed}/{len(results)} cases.")


def _cmd_demo() -> int:
    conn = duckdb.connect(":memory:")
    load_retail_traps(conn)
    ctx = EvalContext(conn, dialect="duckdb", read_only=True, max_turns=10)
    gold_sql = (
        "SELECT s.region, SUM(l.amt_net_lc) AS total_revenue "
        "FROM ord_hdr_t o "
        "JOIN stores s ON o.store_id = s.store_id "
        "JOIN ord_line_t l ON o.ord_id = l.ord_id "
        "WHERE o.status_cd != 'VOID' AND o.is_deleted = 0 AND s.is_test_store = FALSE "
        "GROUP BY s.region"
    )
    out = _demo_agent("Net revenue by region excluding voided, deleted, and test orders", ctx)
    gold_tbl = conn.sql(gold_sql).arrow().read_all()
    cand_tbl = conn.sql(out.final_sql or ctx.last_valid_select or "").arrow().read_all()
    diff = diff_tables(gold_tbl, cand_tbl, gold_sql=gold_sql)
    traj = score_trajectory(ctx.trace)
    res = CaseResult(
        case_id="retail_traps_net_revenue",
        passed=diff.match and traj.passed,
        result_match=diff.match,
        result_reason=diff.reason,
        trajectory=traj,
    )
    _print_results([res])
    conn.close()
    return 0 if res.passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="db-eval", description="Multi-turn DB agent eval harness")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run zero-config multi-turn demo on retail_traps")

    args = parser.parse_args(argv)
    if args.command == "demo":
        return _cmd_demo()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
