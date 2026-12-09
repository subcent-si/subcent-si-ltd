"""Tests for the kernel vocabulary: risk tiers, lifecycle, envelopes, verdicts."""

from __future__ import annotations

import unittest

from subcent_si_ltd.kernel.envelope import (
    TERMINAL_STATES,
    AttemptResult,
    InvalidTransition,
    Outcome,
    RiskTier,
    TaskEnvelope,
    TaskState,
    can_transition,
    ensure_transition,
    signature_for,
)


class RiskTierTests(unittest.TestCase):
    def test_unknown_declaration_resolves_to_most_dangerous_tier(self) -> None:
        for raw in ("", "nuclear", "read-only-ish", "delete_everything"):
            with self.subTest(raw=raw):
                self.assertEqual(RiskTier.from_declaration(raw), RiskTier.IRREVERSIBLE)

    def test_known_declarations_normalise_separator_and_case(self) -> None:
        self.assertEqual(RiskTier.from_declaration("read_only"), RiskTier.READ_ONLY)
        self.assertEqual(RiskTier.from_declaration("  External_Effect "), RiskTier.EXTERNAL_EFFECT)
        self.assertEqual(RiskTier.from_declaration("internal-write"), RiskTier.INTERNAL_WRITE)

    def test_from_rank_clamps(self) -> None:
        self.assertEqual(RiskTier.from_rank(-99), RiskTier.READ_ONLY)
        self.assertEqual(RiskTier.from_rank(99), RiskTier.IRREVERSIBLE)
        self.assertEqual(RiskTier.from_rank(2), RiskTier.EXTERNAL_EFFECT)

    def test_ordering_is_by_blast_radius(self) -> None:
        self.assertLess(RiskTier.READ_ONLY, RiskTier.INTERNAL_WRITE)
        self.assertLess(RiskTier.EXTERNAL_EFFECT, RiskTier.IRREVERSIBLE)


class LifecycleTests(unittest.TestCase):
    def test_legal_edges(self) -> None:
        self.assertTrue(can_transition(TaskState.PENDING, TaskState.READY))
        self.assertTrue(can_transition(TaskState.RUNNING, TaskState.CHECKING))
        self.assertTrue(can_transition(TaskState.CHECKING, TaskState.SUCCEEDED))

    def test_success_requires_having_run(self) -> None:
        self.assertFalse(can_transition(TaskState.PENDING, TaskState.SUCCEEDED))
        self.assertFalse(can_transition(TaskState.READY, TaskState.SUCCEEDED))

    def test_every_non_terminal_state_can_be_refused(self) -> None:
        for state in TaskState:
            if state in TERMINAL_STATES:
                continue
            with self.subTest(state=state):
                self.assertTrue(can_transition(state, TaskState.ESCALATED))

    def test_terminal_states_are_frozen(self) -> None:
        for state in TERMINAL_STATES:
            with self.subTest(state=state):
                for target in TaskState:
                    self.assertFalse(can_transition(state, target))

    def test_ensure_transition_raises_with_both_states_named(self) -> None:
        with self.assertRaises(InvalidTransition) as ctx:
            ensure_transition(TaskState.SUCCEEDED, TaskState.RUNNING)
        message = str(ctx.exception)
        self.assertIn("succeeded", message)
        self.assertIn("running", message)

    def test_state_round_trips_through_value(self) -> None:
        for state in TaskState:
            with self.subTest(state=state):
                self.assertIs(TaskState.from_value(state.value), state)


class TaskEnvelopeTests(unittest.TestCase):
    def test_defaults_are_minimal_authority(self) -> None:
        envelope = TaskEnvelope(task_id="t1", goal="do the thing")
        self.assertEqual(envelope.risk_tier, RiskTier.READ_ONLY)
        self.assertEqual(envelope.max_attempts, 1)
        self.assertEqual(envelope.budget_tokens, 0)

    def test_identity_fields_are_required(self) -> None:
        with self.assertRaises(ValueError):
            TaskEnvelope(task_id="  ", goal="x")
        with self.assertRaises(ValueError):
            TaskEnvelope(task_id="t1", goal="   ")
        with self.assertRaises(ValueError):
            TaskEnvelope(task_id="t1", goal="x", role=" ")

    def test_counters_are_validated(self) -> None:
        with self.assertRaises(ValueError):
            TaskEnvelope(task_id="t1", goal="x", max_attempts=0)
        with self.assertRaises(ValueError):
            TaskEnvelope(task_id="t1", goal="x", budget_tokens=-1)

    def test_definition_hash_is_stable_and_ignores_priority(self) -> None:
        a = TaskEnvelope(task_id="t1", goal="x", dependencies=("b", "a"), priority=1)
        b = TaskEnvelope(task_id="t1", goal="x", dependencies=("a", "b"), priority=999)
        self.assertEqual(a.definition_hash, b.definition_hash)

    def test_definition_hash_detects_contract_drift(self) -> None:
        a = TaskEnvelope(task_id="t1", goal="x")
        b = TaskEnvelope(task_id="t1", goal="x", risk_tier=RiskTier.EXTERNAL_EFFECT)
        self.assertNotEqual(a.definition_hash, b.definition_hash)


class AttemptResultTests(unittest.TestCase):
    def test_negative_counters_rejected(self) -> None:
        with self.assertRaises(ValueError):
            AttemptResult(outcome=Outcome.SUCCESS, tokens=-1)
        with self.assertRaises(ValueError):
            AttemptResult(outcome=Outcome.RETRYABLE, cost_microunit=-5)

    def test_success_cannot_carry_an_error_class(self) -> None:
        with self.assertRaises(ValueError):
            AttemptResult(outcome=Outcome.SUCCESS, error_class="Boom")

    def test_succeeded_flag_tracks_outcome(self) -> None:
        self.assertTrue(AttemptResult(outcome=Outcome.SUCCESS).succeeded)
        self.assertFalse(AttemptResult(outcome=Outcome.RETRYABLE).succeeded)

    def test_outcome_round_trips_through_value(self) -> None:
        for outcome in Outcome:
            with self.subTest(outcome=outcome):
                self.assertIs(Outcome.from_value(outcome.value), outcome)


class SignatureTests(unittest.TestCase):
    def test_signature_groups_role_and_error(self) -> None:
        self.assertEqual(signature_for("worker", "Timeout"), "worker|Timeout")

    def test_blank_fields_get_placeholders_not_empty_strings(self) -> None:
        self.assertEqual(signature_for("", ""), "unknown|unclassified")


if __name__ == "__main__":
    unittest.main()
