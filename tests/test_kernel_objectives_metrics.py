"""Tests for the objective tree and company metrics."""

from __future__ import annotations

import unittest

from subcent_si_ltd.kernel.envelope import TaskState
from subcent_si_ltd.kernel.metrics import (
    GuidanceEffectiveness,
    ObjectiveProgress,
    RoleMetric,
    collect_metrics,
    objective_progress,
)
from subcent_si_ltd.kernel.objectives import Initiative, Objective, ObjectiveState, ObjectiveTree
from subcent_si_ltd.kernel.store import KernelStore


class ObjectiveTests(unittest.TestCase):
    def test_objective_requires_fields(self) -> None:
        with self.assertRaises(ValueError):
            Objective(objective_id="", statement="x", success_metric="m", target=1)
        with self.assertRaises(ValueError):
            Objective(objective_id="o1", statement="", success_metric="m", target=1)
        with self.assertRaises(ValueError):
            Objective(objective_id="o1", statement="x", success_metric="", target=1)
        with self.assertRaises(ValueError):
            Objective(objective_id="o1", statement="x", success_metric="m", target=0)
        with self.assertRaises(ValueError):
            Objective(objective_id="o1", statement="x", success_metric="m", target=1, owner_role="")

    def test_initiative_requires_fields(self) -> None:
        with self.assertRaises(ValueError):
            Initiative(initiative_id="", objective_id="o1", name="x")
        with self.assertRaises(ValueError):
            Initiative(initiative_id="i1", objective_id="", name="x")
        with self.assertRaises(ValueError):
            Initiative(initiative_id="i1", objective_id="o1", name="")

    def test_duplicate_objective_rejected(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        with self.assertRaises(ValueError):
            tree.add_objective(Objective(objective_id="o1", statement="y", success_metric="m", target=1))

    def test_duplicate_initiative_rejected(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="x"))
        with self.assertRaises(ValueError):
            tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="y"))

    def test_initiative_requires_known_objective(self) -> None:
        tree = ObjectiveTree()
        with self.assertRaises(ValueError):
            tree.add_initiative(Initiative(initiative_id="i1", objective_id="ghost", name="x"))

    def test_task_must_serve_one_objective(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_objective(Objective(objective_id="o2", statement="y", success_metric="m", target=1))
        tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("t1",)))
        with self.assertRaises(ValueError):
            tree.add_initiative(Initiative(initiative_id="i2", objective_id="o2", name="y", task_ids=("t1",)))

    def test_objective_of(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("t1",)))
        self.assertEqual(tree.objective_of("t1"), "o1")
        self.assertIsNone(tree.objective_of("ghost"))

    def test_validate_reports_unknown_tasks_and_orphans(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("ghost",)))
        errors = tree.validate(["t1"])
        self.assertTrue(any("unknown task" in e for e in errors))
        self.assertTrue(any("serves no objective" in e for e in errors))

    def test_validate_accepts_consistent_tree(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("t1",)))
        self.assertEqual(tree.validate(["t1"]), ())

    def test_tasks_of(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("b", "a")))
        self.assertEqual(tree.tasks_of("o1"), ("a", "b"))

    def test_rollup_achieved_requires_all_tasks_succeeded(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_initiative(
            Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("t1", "t2"))
        )
        states = {"t1": TaskState.SUCCEEDED, "t2": TaskState.SUCCEEDED}
        self.assertEqual(tree.rollup(states)["o1"], ObjectiveState.ACHIEVED)

    def test_rollup_active_when_any_task_not_succeeded(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_initiative(
            Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("t1", "t2"))
        )
        states = {"t1": TaskState.SUCCEEDED, "t2": TaskState.FAILED}
        self.assertEqual(tree.rollup(states)["o1"], ObjectiveState.ACTIVE)

    def test_rollup_never_achieves_empty_objective(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        self.assertEqual(tree.rollup({})["o1"], ObjectiveState.DRAFT)

    def test_rollup_preserves_abandoned(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(
            Objective(
                objective_id="o1", statement="x", success_metric="m", target=1, state=ObjectiveState.ABANDONED
            )
        )
        tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("t1",)))
        states = {"t1": TaskState.SUCCEEDED}
        self.assertEqual(tree.rollup(states)["o1"], ObjectiveState.ABANDONED)


class MetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = KernelStore()
        self.addCleanup(self.store.close)

    def test_collect_metrics_empty_store(self) -> None:
        metrics = collect_metrics(self.store)
        self.assertEqual(metrics.total_tasks, 0)
        self.assertEqual(metrics.attempts_recorded, 0)
        self.assertEqual(metrics.guidance.success_rate_with, 0.0)

    def test_role_metric_success_rate(self) -> None:
        metric = RoleMetric(
            role="worker", attempts=10, successes=7, failures=3, tokens_consumed=0, cost_microunit=0
        )
        self.assertAlmostEqual(metric.success_rate, 0.7)

    def test_role_metric_zero_attempts(self) -> None:
        metric = RoleMetric(
            role="worker", attempts=0, successes=0, failures=0, tokens_consumed=0, cost_microunit=0
        )
        self.assertEqual(metric.success_rate, 0.0)

    def test_guidance_effectiveness_delta(self) -> None:
        guidance = GuidanceEffectiveness(
            with_guidance_attempts=10,
            with_guidance_successes=8,
            without_guidance_attempts=10,
            without_guidance_successes=5,
        )
        self.assertAlmostEqual(guidance.success_rate_with, 0.8)
        self.assertAlmostEqual(guidance.success_rate_without, 0.5)
        self.assertAlmostEqual(guidance.delta, 0.3)

    def test_objective_progress_ratio(self) -> None:
        progress = ObjectiveProgress(
            objective_id="o1", tasks_total=10, tasks_succeeded=7, state=ObjectiveState.ACTIVE
        )
        self.assertAlmostEqual(progress.ratio, 0.7)

    def test_objective_progress_zero_tasks(self) -> None:
        progress = ObjectiveProgress(
            objective_id="o1", tasks_total=0, tasks_succeeded=0, state=ObjectiveState.DRAFT
        )
        self.assertEqual(progress.ratio, 0.0)

    def test_objective_progress_uses_rollup(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("t1",)))
        states = {"t1": TaskState.SUCCEEDED}
        progress = objective_progress(tree, states)
        self.assertEqual(len(progress), 1)
        self.assertEqual(progress[0].state, ObjectiveState.ACHIEVED)

    def test_objective_progress_accepts_external_rollup(self) -> None:
        tree = ObjectiveTree()
        tree.add_objective(Objective(objective_id="o1", statement="x", success_metric="m", target=1))
        tree.add_initiative(Initiative(initiative_id="i1", objective_id="o1", name="x", task_ids=("t1",)))
        states = {"t1": TaskState.SUCCEEDED}
        external = {"o1": ObjectiveState.ABANDONED}
        progress = objective_progress(tree, states, objective_states=external)
        self.assertEqual(progress[0].state, ObjectiveState.ABANDONED)


if __name__ == "__main__":
    unittest.main()
