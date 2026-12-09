"""Task identity, lifecycle states, risk tiers, and executor verdicts.

This module is the vocabulary of the autonomy kernel. Every unit of agent work is a
``TaskEnvelope`` that declares its own blast radius *before* any policy decision is
made, so guardrails can be evaluated without executing anything.

Fail-closed rule for declarations: an unrecognised risk declaration resolves to the
MOST dangerous tier (a typo must never widen an agent's authority), while malformed
identity fields are rejected outright because a task that cannot be identified cannot
be audited.
"""

from __future__ import annotations

import enum
import hashlib
import json
from dataclasses import dataclass


class RiskTier(enum.IntEnum):
    """Blast radius of a task, ordered from harmless to unrecoverable."""

    READ_ONLY = 0
    INTERNAL_WRITE = 1
    EXTERNAL_EFFECT = 2
    IRREVERSIBLE = 3

    @classmethod
    def from_declaration(cls, raw: str) -> "RiskTier":
        """Parse a task-declared tier; unknown values resolve to ``IRREVERSIBLE``."""
        key = raw.strip().upper().replace("-", "_")
        try:
            return cls[key]
        except KeyError:
            return cls.IRREVERSIBLE

    @classmethod
    def from_rank(cls, rank: int) -> "RiskTier":
        """Clamp a numeric rank into the known range (used for policy ceilings)."""
        if rank <= cls.READ_ONLY.value:
            return cls.READ_ONLY
        if rank >= cls.IRREVERSIBLE.value:
            return cls.IRREVERSIBLE
        return cls(rank)


class TaskState(enum.Enum):
    """Lifecycle of a task inside the orchestration loop."""

    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    CHECKING = "checking"
    RETRY_WAIT = "retry_wait"
    BLOCKED = "blocked"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ESCALATED = "escalated"
    CANCELLED = "cancelled"

    @classmethod
    def from_value(cls, raw: str) -> "TaskState":
        return _STATE_BY_VALUE[raw]


_STATE_BY_VALUE: dict[str, TaskState] = {state.value: state for state in TaskState}

TERMINAL_STATES: frozenset[TaskState] = frozenset(
    {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.ESCALATED, TaskState.CANCELLED}
)

# Governance must be able to refuse work it has not started, so every non-terminal state
# can reach ESCALATED; terminal states stay terminal and success still requires having
# actually run (RUNNING -> CHECKING -> SUCCEEDED).
_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.PENDING: frozenset(
        {TaskState.READY, TaskState.BLOCKED, TaskState.ESCALATED, TaskState.CANCELLED}
    ),
    TaskState.READY: frozenset(
        {TaskState.RUNNING, TaskState.BLOCKED, TaskState.ESCALATED, TaskState.CANCELLED}
    ),
    TaskState.RUNNING: frozenset(
        {
            TaskState.CHECKING,
            TaskState.RETRY_WAIT,
            TaskState.FAILED,
            TaskState.ESCALATED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.CHECKING: frozenset(
        {TaskState.SUCCEEDED, TaskState.RETRY_WAIT, TaskState.FAILED, TaskState.ESCALATED}
    ),
    TaskState.RETRY_WAIT: frozenset(
        {TaskState.READY, TaskState.BLOCKED, TaskState.ESCALATED, TaskState.CANCELLED}
    ),
    TaskState.BLOCKED: frozenset({TaskState.READY, TaskState.ESCALATED, TaskState.CANCELLED}),
    TaskState.SUCCEEDED: frozenset(),
    TaskState.FAILED: frozenset(),
    TaskState.ESCALATED: frozenset(),
    TaskState.CANCELLED: frozenset(),
}


class InvalidTransition(RuntimeError):
    """Raised when a state change is not permitted by the lifecycle contract."""


def can_transition(current: TaskState, target: TaskState) -> bool:
    """Return ``True`` if ``current -> target`` is a legal lifecycle edge."""
    return target in _TRANSITIONS[current]


def ensure_transition(current: TaskState, target: TaskState) -> None:
    """Raise :class:`InvalidTransition` unless the edge is legal."""
    if not can_transition(current, target):
        raise InvalidTransition(f"illegal task transition {current.value} -> {target.value}")


class Outcome(enum.Enum):
    """Verdict classification of a single execution attempt."""

    SUCCESS = "success"
    RETRYABLE = "retryable"
    PERMANENT = "permanent"
    DENIED = "denied"
    TIMEOUT = "timeout"

    @classmethod
    def from_value(cls, raw: str) -> "Outcome":
        return _OUTCOME_BY_VALUE[raw]


_OUTCOME_BY_VALUE: dict[str, Outcome] = {outcome.value: outcome for outcome in Outcome}


@dataclass(frozen=True)
class TaskEnvelope:
    """Declarative contract for one unit of agent work.

    ``risk_tier`` is the task's own declaration and is never trusted to be generous:
    policy compares it against a granted ceiling, and ``budget_tokens == 0`` means no
    budget was granted rather than "unlimited".
    """

    task_id: str
    goal: str
    role: str = "worker"
    objective_id: str = ""
    risk_tier: RiskTier = RiskTier.READ_ONLY
    dependencies: tuple[str, ...] = ()
    max_attempts: int = 1
    budget_tokens: int = 0
    priority: int = 100

    def __post_init__(self) -> None:
        if not self.task_id.strip():
            raise ValueError("task_id must be non-empty")
        if not self.goal.strip():
            raise ValueError(f"{self.task_id}: goal must be non-empty")
        if not self.role.strip():
            raise ValueError(f"{self.task_id}: role must be non-empty")
        if self.max_attempts < 1:
            raise ValueError(f"{self.task_id}: max_attempts must be >= 1")
        if self.budget_tokens < 0:
            raise ValueError(f"{self.task_id}: budget_tokens must be >= 0")

    @property
    def definition_hash(self) -> str:
        """Stable hash of the task contract; a mismatch means the spec drifted."""
        canonical = json.dumps(
            {
                "task_id": self.task_id,
                "goal": self.goal,
                "role": self.role,
                "objective_id": self.objective_id,
                "risk_tier": self.risk_tier.name,
                "dependencies": sorted(self.dependencies),
                "max_attempts": self.max_attempts,
                "budget_tokens": self.budget_tokens,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AttemptResult:
    """What an executor reports back for one attempt.

    Executors are injected into the engine (a deterministic fake in tests, a real agent
    runtime in production); this is the only seam between the kernel and anything that
    actually performs work.
    """

    outcome: Outcome
    error_class: str = ""
    detail: str = ""
    tokens: int = 0
    cost_microunit: int = 0
    duration_ms: int = 0

    def __post_init__(self) -> None:
        if self.tokens < 0 or self.cost_microunit < 0 or self.duration_ms < 0:
            raise ValueError("AttemptResult counters must be >= 0")
        if self.outcome is Outcome.SUCCESS and self.error_class:
            raise ValueError("successful attempts must not carry an error_class")

    @property
    def succeeded(self) -> bool:
        return self.outcome is Outcome.SUCCESS


def signature_for(role: str, error_class: str) -> str:
    """Knowledge signature grouping repeated failures for lesson induction."""
    clean_role = role.strip() or "unknown"
    clean_error = error_class.strip() or "unclassified"
    return f"{clean_role}|{clean_error}"
