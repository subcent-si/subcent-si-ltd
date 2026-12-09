"""Tests for the PDCA orchestration engine: the loop that drives everything else."""

from __future__ import annotations

import unittest

from subcent_si_ltd.config import GovernanceConfig, KernelConfig
from subcent_si_ltd.kernel.clock import FakeClock
from subcent_si_ltd.kernel.engine import OrchestrationEngine
from subcent_si_ltd.kernel.envelope import AttemptResult, Outcome, RiskTier, TaskEnvelope, TaskState
from subcent_si_ltd.kernel.policy import GovernancePolicy
from subcent_si_ltd.kernel.ports import ExecutorUnavailable
from subcent_si_ltd.kernel.store import KernelStore


class RecordingExecutor:
    """Executor that records every call and returns a scripted verdict."""

    def __init__(self, outcomes: list[Outcome] | None = None) -> None:
        self.calls: list[tuple[str, str, int]] = []
        self._outcomes = outcomes or []
        self._index = 0

    def execute(self, envelope: TaskEnvelope, *, guidance: str, attempt: int) -> AttemptResult:
        self.calls.append((envelope.task_id, guidance, attempt))
        if self._index < len(self._outcomes):
            outcome = self._outcomes[self._index]
            self._index += 1
        else:
            outcome = Outcome.SUCCESS
        return AttemptResult(outcome=outcome, tokens=10, cost_microunit=5)


class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = KernelStore()
        self.addCleanup(self.store.close)
        self.clock = FakeClock(1000)
        self.policy = GovernancePolicy(
            GovernanceConfig(
                allowed_roles=("worker",),
                max_risk_tier="irreversible",
                human_gate_tiers=(),
            )
        )
        self.config = KernelConfig(
            enabled=True,
            max_tasks_per_cycle=4,
            max_cycles=10,
            budget_tokens_per_cycle=1000,
            default_max_attempts=1,
        )

    def engine(self, executor: object) -> OrchestrationEngine:
        return OrchestrationEngine(
            store=self.store,
            policy=self.policy,
            executor=executor,  # type: ignore[arg-type]
            config=self.config,
            clock=self.clock,
        )

    def test_disabled_kernel_refuses_to_run(self) -> None:
        config = KernelConfig(enabled=False, budget_tokens_per_cycle=1000)
        engine = OrchestrationEngine(
            store=self.store,
            policy=self.policy,
            executor=RecordingExecutor(),
            config=config,
            clock=self.clock,
        )
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        reports = engine.run(max_cycles=1)
        self.assertEqual(len(reports), 1)
        self.assertFalse(reports[0].ran)
        self.assertIn("disabled", reports[0].notes[0])

    def test_zero_budget_refuses_to_run(self) -> None:
        config = KernelConfig(enabled=True, budget_tokens_per_cycle=0)
        engine = OrchestrationEngine(
            store=self.store,
            policy=self.policy,
            executor=RecordingExecutor(),
            config=config,
            clock=self.clock,
        )
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        reports = engine.run(max_cycles=1)
        self.assertFalse(reports[0].ran)
        self.assertIn("no token budget", reports[0].notes[0])

    def test_successful_task_completes(self) -> None:
        executor = RecordingExecutor([Outcome.SUCCESS])
        engine = self.engine(executor)
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        reports = engine.run(max_cycles=1)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0].ran)
        self.assertEqual(len(executor.calls), 1)
        self.assertEqual(self.store.tasks.states()["t1"], TaskState.SUCCEEDED)

    def test_dependency_ordering(self) -> None:
        executor = RecordingExecutor([Outcome.SUCCESS, Outcome.SUCCESS])
        engine = self.engine(executor)
        engine.submit(
            [
                TaskEnvelope(task_id="a", goal="first"),
                TaskEnvelope(task_id="b", goal="second", dependencies=("a",)),
            ]
        )
        reports = engine.run(max_cycles=5)
        # First cycle runs "a", second cycle runs "b" (dependency satisfied), third cycle: no progress.
        self.assertEqual(len(reports), 3)
        self.assertEqual(reports[0].dispositions[0].task_id, "a")
        self.assertEqual(reports[1].dispositions[0].task_id, "b")

    def test_retryable_outcome_triggers_retry(self) -> None:
        executor = RecordingExecutor([Outcome.RETRYABLE, Outcome.SUCCESS])
        engine = self.engine(executor)
        engine.submit([TaskEnvelope(task_id="t1", goal="do work", max_attempts=2)])
        reports = engine.run(max_cycles=5)
        # First cycle: retryable, second cycle: success, third cycle: no progress (stop).
        self.assertEqual(len(reports), 3)
        self.assertEqual(len(executor.calls), 2)
        self.assertEqual(self.store.tasks.states()["t1"], TaskState.SUCCEEDED)

    def test_permanent_failure_escalates(self) -> None:
        executor = RecordingExecutor([Outcome.PERMANENT])
        engine = self.engine(executor)
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        engine.run(max_cycles=1)
        self.assertEqual(self.store.tasks.states()["t1"], TaskState.FAILED)

    def test_denied_outcome_escalates(self) -> None:
        executor = RecordingExecutor([Outcome.DENIED])
        engine = self.engine(executor)
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        engine.run(max_cycles=1)
        self.assertEqual(self.store.tasks.states()["t1"], TaskState.ESCALATED)

    def test_executor_exception_is_classified(self) -> None:
        class ExplodingExecutor:
            def execute(self, envelope: TaskEnvelope, *, guidance: str, attempt: int) -> AttemptResult:
                raise ExecutorUnavailable("backend down")

        engine = self.engine(ExplodingExecutor())
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        engine.run(max_cycles=1)
        # The exception is classified as RETRYABLE, but max_attempts=1 so the task fails.
        self.assertEqual(self.store.tasks.states()["t1"], TaskState.FAILED)

    def test_budget_exhaustion_escalates(self) -> None:
        config = KernelConfig(enabled=True, max_tasks_per_cycle=4, budget_tokens_per_cycle=5)
        engine = OrchestrationEngine(
            store=self.store,
            policy=self.policy,
            executor=RecordingExecutor([Outcome.SUCCESS]),
            config=config,
            clock=self.clock,
        )
        engine.submit([TaskEnvelope(task_id="t1", goal="do work", budget_tokens=5)])
        engine.run(max_cycles=1)
        # The task consumed 10 tokens but only 5 were granted, so it should escalate.
        self.assertEqual(self.store.tasks.states()["t1"], TaskState.ESCALATED)

    def test_human_gate_parks_task(self) -> None:
        policy = GovernancePolicy(
            GovernanceConfig(
                allowed_roles=("worker",),
                max_risk_tier="irreversible",
                human_gate_tiers=("internal_write",),
            )
        )
        engine = OrchestrationEngine(
            store=self.store,
            policy=policy,
            executor=RecordingExecutor(),
            config=self.config,
            clock=self.clock,
        )
        engine.submit([TaskEnvelope(task_id="t1", goal="do work", risk_tier=RiskTier.INTERNAL_WRITE)])
        engine.run(max_cycles=1)
        self.assertEqual(self.store.tasks.states()["t1"], TaskState.BLOCKED)

    def test_halt_cancels_pending(self) -> None:
        engine = self.engine(RecordingExecutor())
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        cancelled = engine.halt(reason="test halt")
        self.assertEqual(cancelled, 1)
        self.assertEqual(self.store.tasks.states()["t1"], TaskState.CANCELLED)

    def test_audit_chain_verifies_after_run(self) -> None:
        engine = self.engine(RecordingExecutor([Outcome.SUCCESS]))
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        engine.run(max_cycles=1)
        ok, problem = self.store.audit.verify_chain()
        self.assertTrue(ok, problem)

    def test_cycle_report_made_progress(self) -> None:
        engine = self.engine(RecordingExecutor([Outcome.SUCCESS]))
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        reports = engine.run(max_cycles=1)
        self.assertTrue(reports[0].made_progress)

    def test_cycle_report_executed(self) -> None:
        engine = self.engine(RecordingExecutor([Outcome.SUCCESS]))
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        reports = engine.run(max_cycles=1)
        self.assertEqual(reports[0].executed, ("t1",))

    def test_cycle_report_ids_in(self) -> None:
        engine = self.engine(RecordingExecutor([Outcome.SUCCESS]))
        engine.submit([TaskEnvelope(task_id="t1", goal="do work")])
        reports = engine.run(max_cycles=1)
        self.assertEqual(reports[0].ids_in(TaskState.SUCCEEDED), ("t1",))
        self.assertEqual(reports[0].ids_in(TaskState.FAILED), ())


if __name__ == "__main__":
    unittest.main()
