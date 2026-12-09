"""Deterministic dependency graph validation and ready-set computation.

The orchestrator never trusts a task graph handed to it: :meth:`TaskGraph.validate`
rejects unknown, self-referential, and cyclic dependencies before anything runs, and
:meth:`TaskGraph.ready_set` is a pure function of task state so the same input always
produces the same dispatch order (a requirement for replayable audits).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from .envelope import TaskEnvelope, TaskState


class DuplicateTask(ValueError):
    """Raised when two envelopes claim the same ``task_id``."""


class InvalidGraph(ValueError):
    """Raised when a task graph cannot be scheduled (unknown dependency or cycle)."""


class TaskGraph:
    """Immutable set of tasks plus their dependency edges."""

    def __init__(self, tasks: Iterable[TaskEnvelope]) -> None:
        self._tasks: dict[str, TaskEnvelope] = {}
        for task in tasks:
            if task.task_id in self._tasks:
                raise DuplicateTask(f"duplicate task_id {task.task_id!r}")
            self._tasks[task.task_id] = task

    @property
    def tasks(self) -> tuple[TaskEnvelope, ...]:
        return tuple(self._tasks.values())

    def get(self, task_id: str) -> TaskEnvelope | None:
        return self._tasks.get(task_id)

    def validate(self) -> tuple[str, ...]:
        """Return every structural problem found; empty means schedulable.

        Cycles are detected with Kahn's algorithm: whatever nodes remain after the
        topological peel are members of (or feed) a cycle.
        """
        errors: list[str] = []
        for task in self._tasks.values():
            for dep in task.dependencies:
                if dep == task.task_id:
                    errors.append(f"{task.task_id}: depends on itself")
                elif dep not in self._tasks:
                    errors.append(f"{task.task_id}: unknown dependency {dep!r}")

        indegree = {tid: 0 for tid in self._tasks}
        downstream: dict[str, list[str]] = {tid: [] for tid in self._tasks}
        for task in self._tasks.values():
            for dep in set(task.dependencies):
                if dep in self._tasks:
                    indegree[task.task_id] += 1
                    downstream[dep].append(task.task_id)

        queue = sorted(tid for tid, degree in indegree.items() if degree == 0)
        resolved = 0
        while queue:
            current = queue.pop(0)
            resolved += 1
            for child in downstream[current]:
                indegree[child] -= 1
                if indegree[child] == 0:
                    queue.append(child)
            queue.sort()

        if resolved != len(self._tasks):
            stuck = sorted(tid for tid, degree in indegree.items() if degree > 0)
            errors.append("cycle involving: " + ", ".join(stuck))
        return tuple(errors)

    def raise_if_invalid(self) -> None:
        """Raise :class:`InvalidGraph` when the task graph cannot be scheduled."""
        errors = self.validate()
        if errors:
            raise InvalidGraph("; ".join(errors))

    def ready_set(self, states: Mapping[str, TaskState]) -> tuple[str, ...]:
        """Tasks whose dependencies all succeeded and which are still pending.

        Ordering is deterministic: higher priority first (lower numeric value), then
        ``task_id``. States for unknown task ids are ignored.
        """
        ready: list[TaskEnvelope] = []
        for task in self._tasks.values():
            if states.get(task.task_id) is not TaskState.PENDING:
                continue
            if all(states.get(dep) is TaskState.SUCCEEDED for dep in task.dependencies):
                ready.append(task)
        return tuple(t.task_id for t in sorted(ready, key=lambda t: (t.priority, t.task_id)))

    def blocked_set(self, states: Mapping[str, TaskState]) -> tuple[str, ...]:
        """Pending tasks that can never run because a dependency reached a dead end."""
        blocked: list[str] = []
        for task in self._tasks.values():
            if states.get(task.task_id) is not TaskState.PENDING:
                continue
            if any(states.get(dep) in TERMINAL_DEAD_ENDS for dep in task.dependencies):
                blocked.append(task.task_id)
        return tuple(sorted(blocked))

    def dependents_of(self, task_id: str) -> tuple[str, ...]:
        """Direct downstream tasks of ``task_id`` (sorted)."""
        return tuple(sorted(t.task_id for t in self._tasks.values() if task_id in t.dependencies))


TERMINAL_DEAD_ENDS: frozenset[TaskState] = frozenset(
    {TaskState.FAILED, TaskState.ESCALATED, TaskState.CANCELLED}
)
