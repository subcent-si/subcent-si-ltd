"""Company operating metrics derived from durable kernel state.

A for-profit company run by agents still has to answer the same questions: what did we
spend, what did it produce, and is the knowledge loop actually improving outcomes? Every
number here is *derived* from the append-only ledger and task registry — never accepted
from an agent's self-report — so a metric cannot be inflated by whoever produced it.

Fail-closed rules for reporting:

- A rate with no evidence is ``0.0``, never ``1.0``. "Nothing has gone wrong yet" is not
  the same as "everything works".
- Metrics are read-only and deterministic: the same durable state always yields an
  identical report, so a report can be replayed against a snapshot of the ledger.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .envelope import Outcome, TaskState
from .objectives import ObjectiveState, ObjectiveTree
from .store import KernelStore


@dataclass(frozen=True)
class RoleMetric:
    """Outcome statistics for one acting role, straight from the ledger."""

    role: str
    attempts: int
    successes: int
    failures: int
    tokens_consumed: int
    cost_microunit: int

    @property
    def success_rate(self) -> float:
        """Successes over attempts; ``0.0`` when the role has never run."""
        if self.attempts <= 0:
            return 0.0
        return self.successes / self.attempts


@dataclass(frozen=True)
class GuidanceEffectiveness:
    """Whether attempts that carried learned guidance did better than those without.

    This is the measurable half of the PDCA "Act" step: if applying lessons does not
    move the success rate, the knowledge loop is decoration and should be reported as
    such rather than assumed to work.
    """

    with_guidance_attempts: int
    with_guidance_successes: int
    without_guidance_attempts: int
    without_guidance_successes: int

    @property
    def success_rate_with(self) -> float:
        if self.with_guidance_attempts <= 0:
            return 0.0
        return self.with_guidance_successes / self.with_guidance_attempts

    @property
    def success_rate_without(self) -> float:
        if self.without_guidance_attempts <= 0:
            return 0.0
        return self.without_guidance_successes / self.without_guidance_attempts

    @property
    def delta(self) -> float:
        """Lift attributable (loosely) to guidance; negative means it is hurting."""
        return self.success_rate_with - self.success_rate_without


@dataclass(frozen=True)
class ObjectiveProgress:
    """How far an objective has moved, plus its rolled-up state."""

    objective_id: str
    tasks_total: int
    tasks_succeeded: int
    state: ObjectiveState

    @property
    def ratio(self) -> float:
        """Fraction of attributed tasks that succeeded; ``0.0`` when there are none."""
        if self.tasks_total <= 0:
            return 0.0
        return self.tasks_succeeded / self.tasks_total


@dataclass(frozen=True)
class CompanyMetrics:
    """The operating picture of one kernel deployment at a point in time."""

    tasks_by_state: tuple[tuple[str, int], ...]
    roles: tuple[RoleMetric, ...]
    guidance: GuidanceEffectiveness
    tokens_consumed: int
    cost_microunit: int
    attempts_recorded: int
    escalations: int
    human_gate_events: int
    active_lessons: int

    def state_count(self, state: TaskState) -> int:
        """Count of tasks currently in ``state`` (0 when none)."""
        for name, count in self.tasks_by_state:
            if name == state.value:
                return count
        return 0

    @property
    def total_tasks(self) -> int:
        return sum(count for _, count in self.tasks_by_state)


def collect_metrics(store: KernelStore) -> CompanyMetrics:
    """Compute operating metrics from durable state; performs no writes."""
    tasks = store.tasks.all_tasks()
    ledger = store.ledger.rows()

    by_state: dict[str, int] = {}
    for row in tasks:
        by_state[row.state.value] = by_state.get(row.state.value, 0) + 1
    # Every state is reported, including the empty ones, so a report's shape never
    # depends on what happens to have happened.
    tasks_by_state = tuple((state.value, by_state.get(state.value, 0)) for state in TaskState)

    roles: dict[str, RoleMetric] = {}
    role_of_task = {row.task_id: row.role for row in tasks}
    with_guidance_attempts = 0
    with_guidance_successes = 0
    without_guidance_attempts = 0
    without_guidance_successes = 0

    for entry in ledger:
        role = role_of_task.get(entry.task_id, "unknown")
        succeeded = entry.outcome is Outcome.SUCCESS
        current = roles.get(role)
        if current is None:
            current = RoleMetric(
                role=role,
                attempts=0,
                successes=0,
                failures=0,
                tokens_consumed=0,
                cost_microunit=0,
            )
        roles[role] = RoleMetric(
            role=current.role,
            attempts=current.attempts + 1,
            successes=current.successes + (1 if succeeded else 0),
            failures=current.failures + (0 if succeeded else 1),
            tokens_consumed=current.tokens_consumed + entry.tokens,
            cost_microunit=current.cost_microunit + entry.cost_microunit,
        )
        if entry.guidance_applied:
            with_guidance_attempts += 1
            with_guidance_successes += 1 if succeeded else 0
        else:
            without_guidance_attempts += 1
            without_guidance_successes += 1 if succeeded else 0

    guidance = GuidanceEffectiveness(
        with_guidance_attempts=with_guidance_attempts,
        with_guidance_successes=with_guidance_successes,
        without_guidance_attempts=without_guidance_attempts,
        without_guidance_successes=without_guidance_successes,
    )

    escalations = sum(1 for row in tasks if row.state is TaskState.ESCALATED)
    human_gate_events = sum(1 for event in store.audit.rows() if event.event_type == "policy.human_gate")

    return CompanyMetrics(
        tasks_by_state=tasks_by_state,
        roles=tuple(roles[key] for key in sorted(roles)),
        guidance=guidance,
        tokens_consumed=sum(row.tokens_consumed for row in tasks),
        cost_microunit=sum(row.cost_consumed for row in tasks),
        attempts_recorded=len(ledger),
        escalations=escalations,
        human_gate_events=human_gate_events,
        active_lessons=sum(1 for _, _, _, status in store.knowledge.all_lessons() if status == "active"),
    )


def objective_progress(
    tree: ObjectiveTree,
    states: Mapping[str, TaskState],
    *,
    objective_states: Mapping[str, ObjectiveState] | None = None,
) -> tuple[ObjectiveProgress, ...]:
    """Per-objective progress derived from task states (sorted by objective id).

    Rolled-up states come from :meth:`ObjectiveTree.rollup` unless the caller supplies
    them, so there is exactly one rule for "is this objective achieved".
    """
    rolled = tree.rollup(states) if objective_states is None else dict(objective_states)
    progress: list[ObjectiveProgress] = []
    for objective_id in sorted(tree.objectives):
        task_ids = tree.tasks_of(objective_id)
        succeeded = sum(1 for task_id in task_ids if states.get(task_id) is TaskState.SUCCEEDED)
        progress.append(
            ObjectiveProgress(
                objective_id=objective_id,
                tasks_total=len(task_ids),
                tasks_succeeded=succeeded,
                state=rolled.get(objective_id, tree.objectives[objective_id].state),
            )
        )
    return tuple(progress)
