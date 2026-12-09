"""Company-level objectives: the layer above tasks.

A for-profit company does not execute tasks; it pursues outcomes. This module models the
chain *objective → initiative → task* and validates it fail-closed, so an agent cannot
claim credit for work that does not serve a declared outcome, and an objective cannot be
marked achieved while its initiatives are still open.

Nothing here executes anything — it is a declaration layer whose only job is to make the
"why" of a task graph auditable (``TaskEnvelope.objective_id`` links back to it).
"""

from __future__ import annotations

import enum
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from .envelope import TaskState


class ObjectiveState(enum.Enum):
    """Lifecycle of an objective; ``ACHIEVED`` is only reachable via :meth:`ObjectiveTree.rollup`."""

    DRAFT = "draft"
    ACTIVE = "active"
    ACHIEVED = "achieved"
    ABANDONED = "abandoned"


@dataclass(frozen=True)
class Objective:
    """A measurable outcome the company is pursuing.

    ``success_metric`` and ``target`` are required: an objective without a checkable
    metric is a wish, and agents must not be able to declare it achieved by assertion.
    """

    objective_id: str
    statement: str
    success_metric: str
    target: int
    state: ObjectiveState = ObjectiveState.DRAFT
    owner_role: str = "executive"

    def __post_init__(self) -> None:
        if not self.objective_id.strip():
            raise ValueError("objective_id must be non-empty")
        if not self.statement.strip():
            raise ValueError(f"{self.objective_id}: statement must be non-empty")
        if not self.success_metric.strip():
            raise ValueError(f"{self.objective_id}: success_metric must be non-empty")
        if self.target < 1:
            raise ValueError(f"{self.objective_id}: target must be >= 1")
        if not self.owner_role.strip():
            raise ValueError(f"{self.objective_id}: owner_role must be non-empty")


@dataclass(frozen=True)
class Initiative:
    """A bounded programme of work serving exactly one objective."""

    initiative_id: str
    objective_id: str
    name: str
    task_ids: tuple[str, ...] = ()
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.initiative_id.strip():
            raise ValueError("initiative_id must be non-empty")
        if not self.objective_id.strip():
            raise ValueError(f"{self.initiative_id}: objective_id must be non-empty")
        if not self.name.strip():
            raise ValueError(f"{self.initiative_id}: name must be non-empty")


@dataclass
class ObjectiveTree:
    """Objective/initiative registry with fail-closed structural validation.

    Duplicate ids are rejected rather than silently merged, and every task referenced by
    an initiative must belong to exactly one objective — a task serving two objectives
    makes credit assignment (and therefore the knowledge loop) meaningless.
    """

    objectives: dict[str, Objective] = field(default_factory=dict)
    initiatives: dict[str, Initiative] = field(default_factory=dict)

    def add_objective(self, objective: Objective) -> None:
        if objective.objective_id in self.objectives:
            raise ValueError(f"duplicate objective {objective.objective_id!r}")
        self.objectives[objective.objective_id] = objective

    def add_initiative(self, initiative: Initiative) -> None:
        if initiative.initiative_id in self.initiatives:
            raise ValueError(f"duplicate initiative {initiative.initiative_id!r}")
        if initiative.objective_id not in self.objectives:
            raise ValueError(f"{initiative.initiative_id}: unknown objective {initiative.objective_id!r}")
        owner = self._task_owner(initiative_id=initiative.initiative_id)
        for task_id in initiative.task_ids:
            existing = owner.get(task_id)
            if existing is not None and existing != initiative.objective_id:
                raise ValueError(
                    f"task {task_id!r} already belongs to objective {existing!r} via "
                    f"{existing!r}; a task must serve one objective"
                )
        self.initiatives[initiative.initiative_id] = initiative

    def _task_owner(self, *, initiative_id: str) -> dict[str, str]:
        owner: dict[str, str] = {}
        for ini in self.initiatives.values():
            if ini.initiative_id == initiative_id:
                continue
            for task_id in ini.task_ids:
                owner[task_id] = ini.objective_id
        return owner

    def objective_of(self, task_id: str) -> str | None:
        """Objective a task serves, or ``None`` when it is unattributed."""
        for ini in self.initiatives.values():
            if task_id in ini.task_ids:
                return ini.objective_id
        return None

    def validate(self, known_task_ids: Iterable[str]) -> tuple[str, ...]:
        """Return every structural problem; empty means the tree is consistent.

        Orphan tasks (registered but serving no objective) are reported — an autonomous
        company should not be spending on work that cannot be traced to an outcome.
        """
        errors: list[str] = []
        known = set(known_task_ids)
        for ini in self.initiatives.values():
            for task_id in ini.task_ids:
                if task_id not in known:
                    errors.append(f"{ini.initiative_id}: unknown task {task_id!r}")
        attributed = {t for ini in self.initiatives.values() for t in ini.task_ids}
        for task_id in sorted(known - attributed):
            errors.append(f"task {task_id!r} serves no objective")
        return tuple(errors)

    def tasks_of(self, objective_id: str) -> tuple[str, ...]:
        """Every task attributed to ``objective_id`` (sorted, deduplicated)."""
        attributed = {
            task_id
            for ini in self.initiatives.values()
            if ini.objective_id == objective_id
            for task_id in ini.task_ids
        }
        return tuple(sorted(attributed))

    def rollup(self, states: Mapping[str, TaskState]) -> dict[str, ObjectiveState]:
        """Derive each objective's state from the recorded task states.

        Fail-closed rules, in evaluation order:

        - ``ABANDONED`` objectives stay abandoned — a human decision outranks rollups.
        - An objective with *no* tasks can never be ``ACHIEVED`` (nothing was done).
        - ``ACHIEVED`` requires every attributed task to have actually succeeded; any
          failed, escalated, or cancelled task keeps the objective open, because a
          partially delivered outcome is not the declared outcome.
        - Anything else is ``ACTIVE`` once tasks exist, even if they are only pending —
          work has been committed against the objective.

        A task state that is unknown (not present in ``states``) counts as unfinished:
        absence of evidence is never evidence of completion.
        """
        result: dict[str, ObjectiveState] = {}
        for objective_id, objective in self.objectives.items():
            if objective.state is ObjectiveState.ABANDONED:
                result[objective_id] = ObjectiveState.ABANDONED
                continue
            task_ids = self.tasks_of(objective_id)
            if not task_ids:
                result[objective_id] = objective.state
                continue
            task_states = [states.get(task_id) for task_id in task_ids]
            if all(state is TaskState.SUCCEEDED for state in task_states):
                result[objective_id] = ObjectiveState.ACHIEVED
            else:
                result[objective_id] = ObjectiveState.ACTIVE
        return result
