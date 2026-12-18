"""Shared utility helpers for causald."""

from __future__ import annotations

import time
from types import TracebackType


class Timer:
    """Context manager to measure elapsed wall-clock time in milliseconds."""

    def __init__(self) -> None:
        self._start: float = 0.0
        self._end: float | None = None

    @property
    def elapsed_ms(self) -> float:
        """Elapsed time in ms—accurate both inside and after the `with` block."""
        if self._start == 0.0:
            return 0.0
        end = self._end if self._end is not None else time.perf_counter()
        return (end - self._start) * 1000.0

    def __enter__(self) -> Timer:
        self._start = time.perf_counter()
        self._end = None
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._end = time.perf_counter()
