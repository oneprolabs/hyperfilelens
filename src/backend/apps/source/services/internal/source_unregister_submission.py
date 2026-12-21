"""Bounded, content-free timing for the synchronous deregistration submission."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter

logger = logging.getLogger(__name__)


class SourceUnregisterSubmissionTiming:
    def __init__(self) -> None:
        self.started = perf_counter()
        self.milliseconds: dict[str, float] = {}

    @contextmanager
    def measure(self, phase: str) -> Iterator[None]:
        started = perf_counter()
        try:
            yield
        finally:
            self.milliseconds[phase] = self.milliseconds.get(phase, 0) + (
                perf_counter() - started
            ) * 1000

    def log_if_slow(self, *, source_count: int) -> None:
        elapsed = (perf_counter() - self.started) * 1000
        if elapsed >= 2000:
            logger.warning(
                "slow source unregister submission source_count=%d elapsed_ms=%d phase_ms=%s",
                source_count,
                round(elapsed),
                {phase: round(ms) for phase, ms in self.milliseconds.items()},
            )
