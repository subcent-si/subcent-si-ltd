"""Tests for deterministic time and dependency scheduling."""

from __future__ import annotations

import unittest

from subcent_si_ltd.kernel.clock import FakeClock, SystemClock, backoff_ms
from subcent_si_ltd.kernel.dag import (
    TERMINAL_DEAD_ENDS,
    DuplicateTask,
    InvalidGraph,
    TaskGraph,
)
from subcent_si_ltd.kernel.envelope import TaskEnvelope, TaskState


class ClockTests(unittest.TestCase):
    def test_system_clock_uses_injected_source(self) -> None:
        self.assertEqual(SystemClock(source=lambda: 1.5).now_ms(), 1500)

    def test_fake_clock_only_moves_when_asked(self) -> None:
        clock = FakeClock(start_ms=100)
        self.assertEqual(clock.now_ms(), 100)
        self.assertEqual(clock.advance(50), 150)
        self.assertEqual(clock.set(400), 400)

    def test_time_never_rewinds(self) -> None:
        clock = FakeClock(start_ms=500)
        with self.assertRaises(ValueError):
            clock.advance(-1)
        with self.assertRaises(ValueError):
            clock.set(499)
        self.assertEqual(clock.now_ms(), 500)

    def test_negative_start_rejected(self) -> None:
        with self.assertRaises(ValueError):
            FakeClock(start_ms=-1)


class BackoffTests(unittest.TestCase):
    def test_zero_base_means_no_delay(self) -> None:
        for attempt in range(1, 6):
            with self.subTest(attempt=attempt):
                self.assertEqual(backoff_ms(attempt, base_ms=0, cap_ms=10_000), 0)

    def test_growth_is_exponential_and_deterministic(self) -> None:
        plan = [backoff_ms(a, base_ms=100, cap_ms=0) for a in range(1, 5)]
        self.assertEqual(plan, [100, 200, 400, 800])

    def test_cap_bounds_growth(self) -> None:
        self.assertEqual(backoff_ms(10, base_ms=100, cap_ms=1500), 1500)

    def test_shift_is_bounded_so_attempt_cannot_dos(self) -> None:
        self.assertEqual(backoff_ms(10_000, base_ms=1, cap_ms=0), 1 << 20)

    def test_attempt_must_be_one_based(self) -> None:
        with self.assertRaises(ValueError):
            backoff_ms(0, base_ms=100, cap_ms=0)


def _envelope(task_id: str, *, deps: tuple[str, ...] = (), priority: int = 100) -> TaskEnvelope:
    return TaskEnvelope(task_id=task_id, goal=f"goal for {task_id}", dependencies=deps, priority=priority)


class TaskGraphValidationTests(unittest.TestCase):
    def test_accepts_a_well_formed_graph(self) -> None:
        graph = TaskGraph([_envelope("a"), _envelope("b", deps=("a",))])
        self.assertEqual(graph.validate(), ())
        graph.raise_if_invalid()

    def test_duplicate_ids_rejected_at_construction(self) -> None:
        with self.assertRaises(DuplicateTask):
            TaskGraph([_envelope("a"), _envelope("a")])

    def test_self_dependency_and_unknown_dependency_reported(self) -> None:
        graph = TaskGraph([_envelope("a", deps=("a",)), _envelope("b", deps=("ghost",))])
        errors = "\n".join(graph.validate())
        self.assertIn("a: depends on itself", errors)
        self.assertIn("b: unknown dependency 'ghost'", errors)

    def test_cycle_detected_and_named(self) -> None:
        graph = TaskGraph(
            [_envelope("a", deps=("c",)), _envelope("b", deps=("a",)), _envelope("c", deps=("b",))]
        )
        with self.assertRaises(InvalidGraph) as ctx:
            graph.raise_if_invalid()
        self.assertIn("cycle involving: a, b, c", str(ctx.exception))

    def test_diamond_is_not_a_cycle(self) -> None:
        graph = TaskGraph(
            [
                _envelope("a"),
                _envelope("b", deps=("a",)),
                _envelope("c", deps=("a",)),
                _envelope("d", deps=("b", "c")),
            ]
        )
        self.assertEqual(graph.validate(), ())


class ReadySetTests(unittest.TestCase):
    def test_ready_requires_all_dependencies_succeeded(self) -> None:
        graph = TaskGraph([_envelope("a"), _envelope("b", deps=("a",))])
        states = {"a": TaskState.PENDING, "b": TaskState.PENDING}
        self.assertEqual(graph.ready_set(states), ("a",))

        states = {"a": TaskState.RUNNING, "b": TaskState.PENDING}
        self.assertEqual(graph.ready_set(states), ())

        states = {"a": TaskState.SUCCEEDED, "b": TaskState.PENDING}
        self.assertEqual(graph.ready_set(states), ("b",))

    def test_only_pending_tasks_are_candidates(self) -> None:
        graph = TaskGraph([_envelope("a")])
        self.assertEqual(graph.ready_set({"a": TaskState.SUCCEEDED}), ())
        self.assertEqual(graph.ready_set({}), ())

    def test_ordering_is_priority_then_id(self) -> None:
        graph = TaskGraph(
            [
                _envelope("z", priority=1),
                _envelope("m", priority=5),
                _envelope("a", priority=5),
                _envelope("b"),
            ]
        )
        self.assertEqual(
            graph.ready_set({t.task_id: TaskState.PENDING for t in graph.tasks}), ("z", "a", "m", "b")
        )

    def test_blocked_set_follows_dead_ends(self) -> None:
        graph = TaskGraph([_envelope("a"), _envelope("b", deps=("a",))])
        self.assertEqual(graph.blocked_set({"a": TaskState.SUCCEEDED, "b": TaskState.PENDING}), ())
        for dead_end in TERMINAL_DEAD_ENDS:
            with self.subTest(dead_end=dead_end):
                states = {"a": dead_end, "b": TaskState.PENDING}
                self.assertEqual(graph.blocked_set(states), ("b",))

    def test_dependents_of(self) -> None:
        graph = TaskGraph([_envelope("a"), _envelope("c", deps=("a",)), _envelope("b", deps=("a",))])
        self.assertEqual(graph.dependents_of("a"), ("b", "c"))
        self.assertEqual(graph.dependents_of("ghost"), ())

    def test_get(self) -> None:
        graph = TaskGraph([_envelope("a")])
        self.assertIsNotNone(graph.get("a"))
        self.assertIsNone(graph.get("ghost"))


if __name__ == "__main__":
    unittest.main()
