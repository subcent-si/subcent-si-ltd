"""Autonomy kernel: orchestration, guardrails, governance, and the knowledge loop.

Layering (each layer depends only on the ones above it):

1. :mod:`~subcent_si_ltd.kernel.envelope` — vocabulary: task identity, lifecycle, risk tiers.
2. :mod:`~subcent_si_ltd.kernel.clock` / :mod:`~subcent_si_ltd.kernel.dag` — deterministic time and scheduling.
3. :mod:`~subcent_si_ltd.kernel.store` — durable, append-only, hash-chained state.
4. :mod:`~subcent_si_ltd.kernel.policy` — human sovereignty: the only place that says "may run".
5. :mod:`~subcent_si_ltd.kernel.knowledge` — lessons induced from recorded failures.
6. :mod:`~subcent_si_ltd.kernel.engine` — the PDCA loop that drives everything else.
7. :mod:`~subcent_si_ltd.kernel.objectives` / :mod:`~subcent_si_ltd.kernel.metrics` — outcomes and reporting.

The kernel performs no I/O beyond SQLite and never talks to a model: real work happens
behind :class:`ExecutorPort`, injected by the deployment. Standard library only, like the
rest of the package.
"""

from __future__ import annotations

from .clock import Clock, FakeClock, SystemClock, backoff_ms
from .dag import InvalidGraph, TaskGraph
from .engine import CycleReport, OrchestrationEngine, TaskDisposition
from .envelope import (
    AttemptResult,
    InvalidTransition,
    Outcome,
    RiskTier,
    TaskEnvelope,
    TaskState,
)
from .knowledge import KnowledgeService, Lesson
from .metrics import (
    CompanyMetrics,
    GuidanceEffectiveness,
    ObjectiveProgress,
    RoleMetric,
    collect_metrics,
    objective_progress,
)
from .objectives import Initiative, Objective, ObjectiveState, ObjectiveTree
from .policy import Decision, GovernancePolicy, PolicyDecision
from .ports import ExecutorPort, ExecutorUnavailable, TaskTimeout, classify_exception
from .store import AuditRow, ConflictError, KernelStore, LedgerRow, TaskRow

__all__ = [
    "AttemptResult",
    "AuditRow",
    "Clock",
    "CompanyMetrics",
    "ConflictError",
    "CycleReport",
    "Decision",
    "ExecutorPort",
    "ExecutorUnavailable",
    "FakeClock",
    "GovernancePolicy",
    "GuidanceEffectiveness",
    "Initiative",
    "InvalidGraph",
    "InvalidTransition",
    "KernelStore",
    "KnowledgeService",
    "LedgerRow",
    "Lesson",
    "Objective",
    "ObjectiveProgress",
    "ObjectiveState",
    "ObjectiveTree",
    "OrchestrationEngine",
    "Outcome",
    "PolicyDecision",
    "RiskTier",
    "RoleMetric",
    "SystemClock",
    "TaskDisposition",
    "TaskEnvelope",
    "TaskGraph",
    "TaskRow",
    "TaskState",
    "TaskTimeout",
    "backoff_ms",
    "classify_exception",
    "collect_metrics",
    "objective_progress",
]
