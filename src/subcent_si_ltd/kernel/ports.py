"""The single seam between the kernel and anything that performs real work.

Keeping this boundary narrow is what lets the kernel be standard-library only: the
orchestration, guardrail, and knowledge layers are pure Python over a declared port,
while the actual agent runtime (an LLM call, a shell, an HTTP client) lives behind
:class:`ExecutorPort` in whatever deployment needs it.

Fail-closed contract for implementers: :meth:`classify_exception` never maps an error
to ``SUCCESS``. An executor that raises, times out, or returns nothing usable is a
failure to be recorded and retried within bounds — never a silent pass.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .envelope import AttemptResult, Outcome, TaskEnvelope


class TaskTimeout(Exception):
    """Raised by an executor when it exceeded its own wall-clock allowance."""


class ExecutorUnavailable(Exception):
    """Raised when the execution backend cannot be reached at all."""


@runtime_checkable
class ExecutorPort(Protocol):
    """Runs one attempt of a task and reports a verdict.

    Implementations must not raise :class:`AttemptResult`-shaped lies: reporting
    ``SUCCESS`` while work did not happen is the single most damaging failure mode an
    autonomous loop can have. Guidance (the current lesson for the role) is passed in so
    learned knowledge actually reaches the next attempt.
    """

    def execute(self, envelope: TaskEnvelope, *, guidance: str, attempt: int) -> AttemptResult:
        """Execute ``envelope`` and return the verdict for this attempt."""
        ...


def classify_exception(exc: BaseException) -> AttemptResult:
    """Turn an executor exception into a recorded verdict (never a success).

    Mapping is deliberately conservative but not punitive: infrastructure-shaped errors
    become bounded retries, while anything unrecognised is also retried because the
    attempt counter is what bounds the loop. Escalation happens when attempts run out,
    so an unknown error can never produce more than ``max_attempts`` executions.
    """
    if isinstance(exc, TaskTimeout):
        return AttemptResult(outcome=Outcome.TIMEOUT, error_class="TaskTimeout", detail=str(exc))
    if isinstance(exc, ExecutorUnavailable):
        return AttemptResult(outcome=Outcome.RETRYABLE, error_class="ExecutorUnavailable", detail=str(exc))
    return AttemptResult(
        outcome=Outcome.RETRYABLE,
        error_class=type(exc).__name__,
        detail=str(exc) or type(exc).__name__,
    )


def missing_result() -> AttemptResult:
    """Verdict for an executor that returned nothing usable."""
    return AttemptResult(
        outcome=Outcome.RETRYABLE, error_class="NoResult", detail="executor returned no verdict"
    )
