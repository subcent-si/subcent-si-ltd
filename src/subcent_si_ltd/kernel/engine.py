"""The PDCA orchestration loop: plan, do, check, act — under policy and budget.

This module is the only place that *drives* work. Everything it does is derived from
durable state (the task registry), never from in-memory hopes: each cycle re-reads the
ledger-backed task rows, recomputes readiness, and records every verdict as an audit
event before moving on.

Fail-closed rules that define the loop:

- A disabled kernel executes nothing at all — it refuses *before* mutating state.
- Execution requires a positive token budget from configuration. An unset budget is
  "no money granted", not "unlimited".
- Policy decides before execution; ``REQUIRE_HUMAN`` parks a task in ``BLOCKED`` (it is
  reconsidered on later cycles, so an approval that arrives afterwards unblocks it) and
  ``DENIED`` escalates rather than failing silently.
- A task never runs more than ``max_attempts`` times, and backoff is honoured through
  persisted ``not_before_ms`` rather than sleeping in-process.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ..config import KernelConfig
from .clock import Clock, SystemClock, backoff_ms
from .dag import TERMINAL_DEAD_ENDS, TaskGraph
from .envelope import (
    Outcome,
    TaskEnvelope,
    TaskState,
    ensure_transition,
)
from .knowledge import KnowledgeService, Lesson
from .policy import Decision, GovernancePolicy
from .ports import ExecutorPort, classify_exception
from .store import KernelStore, TaskRow


@dataclass(frozen=True)
class TaskDisposition:
    """What happened to one task during a cycle, with an explainable reason."""

    task_id: str
    state: TaskState
    attempts: int
    reason: str


@dataclass(frozen=True)
class CycleReport:
    """Outcome of one PDCA cycle (the artifact a reviewer reads)."""

    cycle_no: int
    ran: bool
    dispositions: tuple[TaskDisposition, ...] = ()
    lessons_created: tuple[Lesson, ...] = ()
    lessons_retired: tuple[int, ...] = ()
    tokens_consumed: int = 0
    cost_consumed: int = 0
    notes: tuple[str, ...] = ()

    def ids_in(self, *states: TaskState) -> tuple[str, ...]:
        """Task ids that ended the cycle in any of ``states`` (sorted)."""
        wanted = set(states)
        return tuple(sorted(d.task_id for d in self.dispositions if d.state in wanted))

    @property
    def executed(self) -> tuple[str, ...]:
        """Tasks that actually consumed an attempt this cycle."""
        return tuple(sorted({d.task_id for d in self.dispositions if d.attempts > 0}))

    @property
    def made_progress(self) -> bool:
        """Whether any task moved; false means the loop should stop instead of spinning."""
        return any(d.attempts > 0 for d in self.dispositions)


class OrchestrationEngine:
    """Runs bounded PDCA cycles over a durable task registry."""

    def __init__(
        self,
        *,
        store: KernelStore,
        policy: GovernancePolicy,
        executor: ExecutorPort,
        config: KernelConfig,
        clock: Clock | None = None,
        knowledge: KnowledgeService | None = None,
        lease_owner: str = "kernel",
    ) -> None:
        self._store = store
        self._policy = policy
        self._executor = executor
        self._config = config
        self._clock = clock if clock is not None else SystemClock()
        self._knowledge = knowledge if knowledge is not None else KnowledgeService(store)
        self._lease_owner = lease_owner.strip() or "kernel"

    @property
    def knowledge(self) -> KnowledgeService:
        return self._knowledge

    @property
    def config(self) -> KernelConfig:
        return self._config

    # ---------------------------------------------------------------- registration

    def submit(self, envelopes: Iterable[TaskEnvelope]) -> tuple[str, ...]:
        """Register tasks after validating the graph; returns newly registered ids.

        Dependencies may point at tasks already in the registry or at other tasks in the
        same batch — nothing else. Registering work is allowed while the kernel is
        disabled (a human can queue a plan), but executing it is not.
        """
        batch = tuple(envelopes)
        if not batch:
            return ()
        self._validate(batch)
        registered: list[str] = []
        for envelope in batch:
            if self._store.tasks.upsert(envelope):
                registered.append(envelope.task_id)
                self._store.audit.emit(
                    "task.registered",
                    envelope.task_id,
                    {
                        "role": envelope.role,
                        "risk_tier": envelope.risk_tier.name,
                        "definition_hash": envelope.definition_hash[:12],
                    },
                )
        return tuple(registered)

    def _validate(self, batch: tuple[TaskEnvelope, ...]) -> None:
        """Reject unknown/cyclic dependencies before anything is persisted."""
        known_ids = {envelope.task_id for envelope in batch}
        errors: list[str] = []
        for envelope in batch:
            for dep in envelope.dependencies:
                if dep == envelope.task_id:
                    errors.append(f"{envelope.task_id}: depends on itself")
                elif dep not in known_ids and self._store.tasks.get(dep) is None:
                    errors.append(f"{envelope.task_id}: unknown dependency {dep!r}")
        if errors:
            raise ValueError("; ".join(sorted(errors)))

    # --------------------------------------------------------------------------- run

    def run(self, max_cycles: int | None = None) -> tuple[CycleReport, ...]:
        """Run up to ``max_cycles`` cycles, stopping early when no progress is possible."""
        limit = self._config.max_cycles if max_cycles is None else max(1, max_cycles)
        reports: list[CycleReport] = []
        for _ in range(limit):
            report = self.run_cycle()
            reports.append(report)
            if not report.ran or not report.made_progress:
                break
        return tuple(reports)

    def run_cycle(self) -> CycleReport:
        """Execute one plan/do/check/act cycle and return its report."""
        current, _, _ = self._store.cycle_state()
        if not self._config.enabled:
            reason = "kernel is disabled (SUBCENT_KERNEL_ENABLED)"
            self._store.audit.emit("cycle.refused", "", {"reason": reason})
            return CycleReport(cycle_no=current, ran=False, notes=(reason,))

        budget = self._config.budget_tokens_per_cycle
        if budget <= 0:
            reason = "no token budget granted (budget_tokens_per_cycle must be > 0)"
            self._store.audit.emit("cycle.refused", "", {"reason": reason})
            return CycleReport(cycle_no=current, ran=False, notes=(reason,))

        cycle_no, _, _ = self._store.open_cycle()
        rows = {row.task_id: row for row in self._store.tasks.all_tasks()}
        graph = TaskGraph(_envelope(row) for row in rows.values())
        graph.raise_if_invalid()
        states = {task_id: row.state for task_id, row in rows.items()}

        notes: list[str] = []
        dispositions: list[TaskDisposition] = []

        # --- Plan -----------------------------------------------------------------
        for task_id in graph.blocked_set(states):
            self._move(task_id, TaskState.BLOCKED)
            states[task_id] = TaskState.BLOCKED
            dispositions.append(
                TaskDisposition(task_id, TaskState.BLOCKED, 0, "dependency reached a dead end")
            )

        candidates: list[str] = []
        seen: set[str] = set()
        now_ms = self._clock.now_ms()

        def add_candidate(task_id: str) -> None:
            if task_id in seen:
                return
            seen.add(task_id)
            candidates.append(task_id)

        for task_id in graph.ready_set(states):
            add_candidate(task_id)

        # A task left in READY (e.g. by a cycle that ran out of budget) is still runnable;
        # readiness must not be encoded only in the PENDING state or work would stall.
        for row in sorted(rows.values(), key=lambda r: (r.priority, r.task_id)):
            if row.state is TaskState.READY and not any(
                states.get(dep) in TERMINAL_DEAD_ENDS for dep in row.dependencies
            ):
                add_candidate(row.task_id)

        # Backoff is persisted, so a retry becomes eligible on a later cycle rather
        # than through an in-process sleep.
        waiting = 0
        for row in sorted(rows.values(), key=lambda r: (r.priority, r.task_id)):
            if row.state is not TaskState.RETRY_WAIT:
                continue
            if row.not_before_ms > now_ms:
                waiting += 1
                continue
            if any(states.get(dep) in TERMINAL_DEAD_ENDS for dep in row.dependencies):
                self._move(row.task_id, TaskState.BLOCKED)
                states[row.task_id] = TaskState.BLOCKED
                continue
            add_candidate(row.task_id)

        # A task blocked on a human gate is reconsidered every cycle: an approval that
        # arrives later must actually unblock it.
        for row in sorted(rows.values(), key=lambda r: (r.priority, r.task_id)):
            if row.state is not TaskState.BLOCKED:
                continue
            if any(states.get(dep) in TERMINAL_DEAD_ENDS for dep in row.dependencies):
                continue
            if all(states.get(dep) is TaskState.SUCCEEDED for dep in row.dependencies):
                add_candidate(row.task_id)

        if waiting:
            notes.append(f"{waiting} task(s) waiting on retry backoff")
        if not candidates:
            notes.append("no runnable work")

        # --- Do / Check -----------------------------------------------------------
        tokens_used = 0
        cost_used = 0
        executed = 0
        for task_id in sorted(candidates, key=lambda tid: (rows[tid].priority, tid)):
            if executed >= self._config.max_tasks_per_cycle:
                notes.append(f"per-cycle task limit reached ({self._config.max_tasks_per_cycle})")
                break

            row = rows[task_id]
            envelope = _envelope(row)

            decision = self._policy.evaluate(
                role=envelope.role,
                risk_tier=envelope.risk_tier,
                task_id=envelope.task_id,
                definition_hash=row.definition_hash,
                approvals=self._store.approvals.principals(envelope.task_id, row.definition_hash),
                vetoes=self._store.approvals.veto_principals(envelope.task_id, row.definition_hash),
            )

            if decision.decision is Decision.REQUIRE_HUMAN:
                self._move(task_id, TaskState.BLOCKED)
                states[task_id] = TaskState.BLOCKED
                self._store.audit.emit("policy.human_gate", task_id, {"reason": decision.reason})
                dispositions.append(TaskDisposition(task_id, TaskState.BLOCKED, 0, decision.reason))
                continue

            if decision.decision is Decision.DENIED:
                self._move(task_id, TaskState.ESCALATED)
                states[task_id] = TaskState.ESCALATED
                self._store.audit.emit("policy.denied", task_id, {"reason": decision.reason})
                dispositions.append(TaskDisposition(task_id, TaskState.ESCALATED, 0, decision.reason))
                continue

            if row.state is not TaskState.RUNNING:
                self._move(task_id, TaskState.READY)
                states[task_id] = TaskState.READY

            if tokens_used >= budget:
                notes.append("cycle token budget exhausted")
                break

            disposition, spent_tokens, spent_cost = self._attempt(envelope, row, cycle_no=cycle_no)
            dispositions.append(disposition)
            states[task_id] = disposition.state
            executed += 1
            tokens_used += spent_tokens
            cost_used += spent_cost
            after = self._store.tasks.get(task_id)
            if after is not None:
                rows[task_id] = after

        # --- Act ------------------------------------------------------------------
        lessons_created = self._knowledge.induce_lessons()
        lessons_retired = self._knowledge.retire_ineffective()
        for lesson in lessons_created:
            self._store.audit.emit("lesson.created", lesson.role, {"lesson_id": lesson.lesson_id})
        for lesson_id in lessons_retired:
            self._store.audit.emit("lesson.retired", str(lesson_id), {})

        _, cycle_tokens, cycle_cost = self._store.cycle_state()
        return CycleReport(
            cycle_no=cycle_no,
            ran=True,
            dispositions=tuple(dispositions),
            lessons_created=lessons_created,
            lessons_retired=lessons_retired,
            tokens_consumed=cycle_tokens if cycle_tokens else tokens_used,
            cost_consumed=cycle_cost if cycle_cost else cost_used,
            notes=tuple(notes),
        )

    # ------------------------------------------------------------------ single task

    def _attempt(
        self, envelope: TaskEnvelope, row: TaskRow, *, cycle_no: int
    ) -> tuple[TaskDisposition, int, int]:
        """Run one attempt of ``envelope`` and record the verdict as a fact.

        Returns the disposition plus the tokens/cost this attempt consumed so the caller
        can enforce the per-cycle budget without re-deriving deltas from task totals.
        """
        task_id = envelope.task_id
        if envelope.budget_tokens > 0 and row.tokens_consumed >= envelope.budget_tokens:
            reason = f"task budget exhausted ({row.tokens_consumed}/{envelope.budget_tokens} tokens)"
            self._move(task_id, TaskState.ESCALATED)
            self._store.audit.emit("budget.exhausted", task_id, {"reason": reason})
            return TaskDisposition(task_id, TaskState.ESCALATED, row.attempts, reason), 0, 0

        guidance = self._knowledge.guidance_for(envelope.role)
        guidance_applied = bool(guidance)

        self._move(task_id, TaskState.RUNNING)
        attempt = self._store.tasks.begin_attempt(task_id, f"{self._lease_owner}:{cycle_no}")

        try:
            result = self._executor.execute(envelope, guidance=guidance, attempt=attempt)
        except Exception as exc:  # noqa: BLE001 - executor boundary; mapped, never swallowed
            result = classify_exception(exc)

        self._store.ledger.append(
            task_id=task_id,
            attempt=attempt,
            outcome=result.outcome,
            error_class=result.error_class,
            detail=result.detail,
            tokens=result.tokens,
            cost_microunit=result.cost_microunit,
            duration_ms=result.duration_ms,
            guidance_applied=guidance_applied,
        )
        if result.tokens or result.cost_microunit:
            self._store.tasks.add_consumption(task_id, tokens=result.tokens, cost=result.cost_microunit)
            self._store.record_cycle_consumption(tokens=result.tokens, cost=result.cost_microunit)
        self._knowledge.record_attempt(
            role=envelope.role,
            outcome=result.outcome,
            error_class=result.error_class,
            detail=result.detail,
            guidance_applied=guidance_applied,
        )
        self._store.tasks.release_lease(task_id)

        # --- Check: trust the recorded fact, not the in-memory verdict. -----------
        recorded = [r for r in self._store.ledger.rows(task_id) if r.attempt == attempt]
        if not recorded:
            self._move(task_id, TaskState.FAILED)
            reason = "attempt produced no ledger record"
            self._store.audit.emit("check.failed", task_id, {"reason": reason})
            return TaskDisposition(task_id, TaskState.FAILED, attempt, reason), 0, 0

        fact = recorded[-1]
        spent_tokens = fact.tokens
        spent_cost = fact.cost_microunit
        self._move(task_id, TaskState.CHECKING)

        if envelope.budget_tokens > 0 and (row.tokens_consumed + spent_tokens) > envelope.budget_tokens:
            reason = f"attempt exceeded task budget ({spent_tokens} tokens)"
            self._store.audit.emit("budget.overrun", task_id, {"reason": reason})
            self._move(task_id, TaskState.ESCALATED)
            return TaskDisposition(task_id, TaskState.ESCALATED, attempt, reason), spent_tokens, spent_cost

        if fact.outcome is Outcome.SUCCESS:
            self._move(task_id, TaskState.SUCCEEDED)
            reason = "succeeded"
        elif fact.outcome is Outcome.PERMANENT:
            self._move(task_id, TaskState.FAILED)
            reason = f"permanent failure: {fact.error_class or 'unspecified'}"
        elif fact.outcome is Outcome.DENIED:
            self._move(task_id, TaskState.ESCALATED)
            reason = "executor refused the task"
        else:
            if attempt < envelope.max_attempts:
                delay = backoff_ms(
                    attempt,
                    base_ms=self._config.retry_backoff_base_ms,
                    cap_ms=self._config.retry_backoff_cap_ms,
                )
                self._move(task_id, TaskState.RETRY_WAIT)
                self._store.tasks.set_not_before(task_id, self._clock.now_ms() + delay)
                reason = (
                    f"{fact.outcome.value}: retrying in {delay}ms (attempt {attempt}/{envelope.max_attempts})"
                )
            else:
                self._move(task_id, TaskState.FAILED)
                reason = f"attempts exhausted ({attempt}/{envelope.max_attempts}): {fact.error_class or 'unspecified'}"

        self._store.audit.emit(
            "task.verdict",
            task_id,
            {"attempt": attempt, "outcome": fact.outcome.value, "reason": reason},
        )
        return (
            TaskDisposition(task_id, self._state_of(task_id), attempt, reason),
            spent_tokens,
            spent_cost,
        )

    # ------------------------------------------------------------------- primitives

    def halt(self, *, reason: str = "manual halt") -> int:
        """Kill switch: cancel everything not yet running and record the halt."""
        cancelled = self._store.tasks.cancel_pending()
        self._store.audit.emit("kernel.halt", "", {"cancelled": cancelled, "reason": reason})
        return cancelled

    def _state_of(self, task_id: str) -> TaskState:
        row = self._store.tasks.get(task_id)
        if row is None:  # pragma: no cover - the registry owns the row we just wrote
            raise KeyError(task_id)
        return row.state

    def _move(self, task_id: str, target: TaskState) -> None:
        """Persist a lifecycle edge, rejecting illegal ones before they are written."""
        current = self._state_of(task_id)
        if current is target:
            return
        ensure_transition(current, target)
        self._store.tasks.set_state(task_id, target)
        self._store.audit.emit("task.state", task_id, {"from": current.value, "to": target.value})


def _envelope(row: TaskRow) -> TaskEnvelope:
    """Rebuild the declared contract from durable state."""
    return TaskEnvelope(
        task_id=row.task_id,
        goal=row.goal,
        role=row.role,
        objective_id=row.objective_id,
        risk_tier=row.risk_tier,
        dependencies=row.dependencies,
        max_attempts=row.max_attempts,
        budget_tokens=row.budget_tokens,
        priority=row.priority,
    )
