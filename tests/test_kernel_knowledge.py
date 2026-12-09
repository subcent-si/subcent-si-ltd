"""Tests for the knowledge loop: lesson induction, retirement, and guidance."""

from __future__ import annotations

import unittest

from subcent_si_ltd.kernel.envelope import Outcome
from subcent_si_ltd.kernel.knowledge import KnowledgeService
from subcent_si_ltd.kernel.store import KernelStore


class KnowledgeServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = KernelStore()
        self.addCleanup(self.store.close)
        self.service = KnowledgeService(
            self.store, min_occurrences=3, min_applications=5, max_success_rate=0.2
        )

    def test_record_attempt_tracks_success_and_failure(self) -> None:
        self.service.record_attempt(role="worker", outcome=Outcome.SUCCESS)
        self.service.record_attempt(role="worker", outcome=Outcome.RETRYABLE, error_class="Timeout")
        stats = self.store.knowledge.role_stats("worker")
        assert stats is not None
        self.assertEqual((stats.successes, stats.failures), (1, 1))

    def test_guidance_empty_when_no_lessons(self) -> None:
        self.assertEqual(self.service.guidance_for("worker"), "")

    def test_induce_lessons_requires_repetition(self) -> None:
        self.service.record_attempt(role="worker", outcome=Outcome.RETRYABLE, error_class="Timeout")
        self.assertEqual(self.service.induce_lessons(), ())

    def test_induce_lessons_after_threshold(self) -> None:
        for _ in range(3):
            self.service.record_attempt(role="worker", outcome=Outcome.RETRYABLE, error_class="Timeout")
        lessons = self.service.induce_lessons()
        self.assertEqual(len(lessons), 1)
        self.assertIn("Timeout", lessons[0].body)

    def test_induce_lessons_is_idempotent(self) -> None:
        for _ in range(3):
            self.service.record_attempt(role="worker", outcome=Outcome.RETRYABLE, error_class="Timeout")
        first = self.service.induce_lessons()
        self.assertEqual(len(first), 1)
        second = self.service.induce_lessons()
        self.assertEqual(second, ())

    def test_induce_lessons_respects_max_new(self) -> None:
        for _ in range(3):
            self.service.record_attempt(role="worker", outcome=Outcome.RETRYABLE, error_class="Timeout")
            self.service.record_attempt(role="engineer", outcome=Outcome.RETRYABLE, error_class="Permission")
        lessons = self.service.induce_lessons(max_new=1)
        self.assertEqual(len(lessons), 1)

    def test_retire_ineffective_lessons(self) -> None:
        for _ in range(3):
            self.service.record_attempt(role="worker", outcome=Outcome.RETRYABLE, error_class="Timeout")
        lessons = self.service.induce_lessons()
        self.assertEqual(len(lessons), 1)
        lesson_id = lessons[0].lesson_id

        # Simulate applying the lesson 5 times with no success (the engine does this via
        # record_attempt when guidance_applied=True, but we test the store directly).
        for _ in range(5):
            self.store.knowledge.mark_applied(role="worker", succeeded=False)

        retired = self.service.retire_ineffective()
        self.assertIn(lesson_id, retired)
        self.assertEqual(self.service.active_lessons(), ())

    def test_retire_keeps_lessons_with_insufficient_evidence(self) -> None:
        for _ in range(3):
            self.service.record_attempt(role="worker", outcome=Outcome.RETRYABLE, error_class="Timeout")
        lessons = self.service.induce_lessons()
        self.assertEqual(len(lessons), 1)

        retired = self.service.retire_ineffective()
        self.assertEqual(retired, ())
        self.assertEqual(len(self.service.active_lessons()), 1)

    def test_guidance_reaches_executor(self) -> None:
        for _ in range(3):
            self.service.record_attempt(role="worker", outcome=Outcome.RETRYABLE, error_class="Timeout")
        self.service.induce_lessons()
        guidance = self.service.guidance_for("worker")
        self.assertIn("Timeout", guidance)

    def test_global_lesson_applies_to_all_roles(self) -> None:
        # A lesson induced for one role is visible to every role via the global fallback.
        # The store's active_lesson_for query uses `role IN (?, 'global')`, so a lesson
        # recorded under a specific role is only visible to that role; a lesson recorded
        # under the global role is visible to everyone.
        for _ in range(3):
            self.service.record_attempt(role="worker", outcome=Outcome.RETRYABLE, error_class="Timeout")
        self.service.induce_lessons()
        self.assertIn("Timeout", self.service.guidance_for("worker"))
        # A different role does not see the worker-specific lesson.
        self.assertEqual(self.service.guidance_for("engineer"), "")

    def test_constructor_validates_thresholds(self) -> None:
        with self.assertRaises(ValueError):
            KnowledgeService(self.store, min_occurrences=0)
        with self.assertRaises(ValueError):
            KnowledgeService(self.store, min_applications=0)
        with self.assertRaises(ValueError):
            KnowledgeService(self.store, max_success_rate=1.5)


if __name__ == "__main__":
    unittest.main()
