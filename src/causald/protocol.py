"""Core protocol types for causald agents and trace recording."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from causald.proxy import EvalContext


@dataclass
class AgentOutput:
    """Structured output returned by an agent entrypoint."""

    answer: str | None = None
    final_sql: str | None = None
    clarification_request: str | None = None


@dataclass
class TraceEvent:
    """Single SQL execution event captured at the database boundary."""

    turn: int
    sql: str
    success: bool
    latency_ms: float
    rows_returned: int = 0
    error: str | None = None
    is_probe: bool = False
    safety_violation: str | None = None
    columns: list[str] = field(default_factory=list)


class AgentFn(Protocol):
    """Protocol that user-supplied agents must satisfy."""

    def __call__(self, question: str, ctx: EvalContext) -> AgentOutput | str: ...
