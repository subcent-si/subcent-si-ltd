"""Tests for the durable, tamper-evident state layer."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from subcent_si_ltd.kernel.envelope import Outcome, RiskTier, TaskEnvelope, TaskState
from subcent_si_ltd.kernel.store import ConflictError, KernelStore, count_rows


class StoreBase(unittest.TestCase):
    def setUp(self) -> None:
        self.store = KernelStore()
        self.addCleanup(self.store.close)

    def envelope(self, task_id: str = "t1", **overrides: object) -> TaskEnvelope:
        params: dict[str, object] = {"task_id": task_id, "goal": f"goal for {task_id}"}
        params.update(overrides)
        return TaskEnvelope(**params)  # type: ignore[arg-type]


class MigrationTests(StoreBase):
    def test_schema_version_recorded(self) -> None:
        row = self.store._conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        self.assertIsNotNone(row)

    def test_newer_database_than_build_is_refused(self) -> None:
        path = Path(tempfile.mkstemp(suffix=".sqlite3")[1])
        first = KernelStore(path)
        first.close()
        conn = sqlite3.connect(str(path))
        conn.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
        conn.commit()
        conn.close()
        with self.assertRaises(ConflictError):
            KernelStore(path)

    def test_reopening_same_file_is_idempotent(self) -> None:
        path = Path(tempfile.mkstemp(suffix=".sqlite3")[1])
        first = KernelStore(path)
        first.tasks.upsert(self.envelope())
        first.close()
        second = KernelStore(path)
        self.addCleanup(second.close)
        self.assertIsNotNone(second.tasks.get("t1"))


class TaskRegistryTests(StoreBase):
    def test_upsert_inserts_then_is_idempotent(self) -> None:
        envelope = self.envelope()
        self.assertTrue(self.store.tasks.upsert(envelope))
        self.assertFalse(self.store.tasks.upsert(envelope))

    def test_conflicting_definition_hash_raises(self) -> None:
        self.store.tasks.upsert(self.envelope())
        with self.assertRaises(ConflictError):
            self.store.tasks.upsert(self.envelope(goal="a different goal"))

    def test_new_task_starts_pending_with_zero_counters(self) -> None:
        self.store.tasks.upsert(self.envelope())
        row = self.store.tasks.get("t1")
        assert row is not None
        self.assertIs(row.state, TaskState.PENDING)
        self.assertEqual(row.attempts, 0)
        self.assertEqual(row.tokens_consumed, 0)
        self.assertEqual(row.not_before_ms, 0)
        self.assertEqual(row.lease_owner, "")

    def test_round_trips_declaration(self) -> None:
        self.store.tasks.upsert(
            self.envelope(
                role="engineer",
                objective_id="obj-1",
                risk_tier=RiskTier.EXTERNAL_EFFECT,
                dependencies=("z", "a"),
                max_attempts=4,
                budget_tokens=500,
                priority=7,
            )
        )
        row = self.store.tasks.get("t1")
        assert row is not None
        self.assertEqual(row.role, "engineer")
        self.assertEqual(row.objective_id, "obj-1")
        self.assertIs(row.risk_tier, RiskTier.EXTERNAL_EFFECT)
        self.assertEqual(row.dependencies, ("a", "z"))
        self.assertEqual((row.max_attempts, row.budget_tokens, row.priority), (4, 500, 7))

    def test_set_state_rejects_unknown_task(self) -> None:
        with self.assertRaises(ConflictError):
            self.store.tasks.set_state("ghost", TaskState.READY)

    def test_begin_attempt_increments_and_leases_atomically(self) -> None:
        self.store.tasks.upsert(self.envelope())
        self.assertEqual(self.store.tasks.begin_attempt("t1", "kernel:1"), 1)
        self.assertEqual(self.store.tasks.begin_attempt("t1", "kernel:2"), 2)
        row = self.store.tasks.get("t1")
        assert row is not None
        self.assertEqual(row.attempts, 2)
        self.assertEqual(row.lease_owner, "kernel:2")

    def test_begin_attempt_rejects_unknown_task(self) -> None:
        with self.assertRaises(ConflictError):
            self.store.tasks.begin_attempt("ghost", "kernel:1")

    def test_consumption_accumulates_and_negative_is_refused(self) -> None:
        self.store.tasks.upsert(self.envelope())
        self.store.tasks.add_consumption("t1", tokens=10, cost=3)
        self.store.tasks.add_consumption("t1", tokens=5, cost=2)
        row = self.store.tasks.get("t1")
        assert row is not None
        self.assertEqual((row.tokens_consumed, row.cost_consumed), (15, 5))
        with self.assertRaises(ValueError):
            self.store.tasks.add_consumption("t1", tokens=-1, cost=0)

    def test_not_before_negative_rejected(self) -> None:
        self.store.tasks.upsert(self.envelope())
        with self.assertRaises(ValueError):
            self.store.tasks.set_not_before("t1", -1)

    def test_cancel_pending_spares_running_and_terminal(self) -> None:
        for task_id, state in (
            ("p", TaskState.PENDING),
            ("r", TaskState.READY),
            ("w", TaskState.RETRY_WAIT),
            ("run", TaskState.RUNNING),
            ("s", TaskState.SUCCEEDED),
        ):
            self.store.tasks.upsert(self.envelope(task_id))
            self.store.tasks.set_state(task_id, state)
        self.assertEqual(self.store.tasks.cancel_pending(), 3)
        states = self.store.tasks.states()
        self.assertIs(states["p"], TaskState.CANCELLED)
        self.assertIs(states["run"], TaskState.RUNNING)
        self.assertIs(states["s"], TaskState.SUCCEEDED)

    def test_states_snapshot_covers_every_task(self) -> None:
        self.store.tasks.upsert(self.envelope("a"))
        self.store.tasks.upsert(self.envelope("b"))
        self.assertEqual(self.store.tasks.states(), {"a": TaskState.PENDING, "b": TaskState.PENDING})


class LedgerTests(StoreBase):
    def test_append_is_ordered_and_records_the_verdict(self) -> None:
        first = self.store.ledger.append(
            task_id="t1", attempt=1, outcome=Outcome.RETRYABLE, error_class="Boom"
        )
        second = self.store.ledger.append(task_id="t1", attempt=2, outcome=Outcome.SUCCESS, tokens=9)
        self.assertLess(first, second)
        rows = self.store.ledger.rows("t1")
        self.assertEqual([r.outcome for r in rows], [Outcome.RETRYABLE, Outcome.SUCCESS])
        self.assertEqual(rows[1].tokens, 9)

    def test_attempt_must_be_one_based(self) -> None:
        with self.assertRaises(ValueError):
            self.store.ledger.append(task_id="t1", attempt=0, outcome=Outcome.SUCCESS)

    def test_guidance_flag_round_trips(self) -> None:
        self.store.ledger.append(task_id="t1", attempt=1, outcome=Outcome.SUCCESS, guidance_applied=True)
        self.assertTrue(self.store.ledger.rows("t1")[0].guidance_applied)

    def test_rows_without_filter_returns_everything_in_insertion_order(self) -> None:
        self.store.ledger.append(task_id="a", attempt=1, outcome=Outcome.SUCCESS)
        self.store.ledger.append(task_id="b", attempt=1, outcome=Outcome.PERMANENT)
        self.assertEqual([r.task_id for r in self.store.ledger.rows()], ["a", "b"])


class KnowledgeStatsTests(StoreBase):
    def test_repeated_attempts_for_one_role_accumulate(self) -> None:
        for _ in range(3):
            self.store.knowledge.record(
                role="worker", succeeded=False, error_class="Timeout", signature="w|Timeout"
            )
        self.store.knowledge.record(role="worker", succeeded=True)
        stats = self.store.knowledge.role_stats("worker")
        assert stats is not None
        self.assertEqual((stats.successes, stats.failures), (1, 3))
        self.assertEqual(stats.last_error_class, "Timeout")

    def test_role_without_history_has_no_stats(self) -> None:
        self.assertIsNone(self.store.knowledge.role_stats("nobody"))

    def test_signature_occurrences_accumulate_with_latest_detail(self) -> None:
        self.store.knowledge.record(
            role="w", succeeded=False, error_class="E", signature="w|E", detail="first"
        )
        self.store.knowledge.record(
            role="w", succeeded=False, error_class="E", signature="w|E", detail="second"
        )
        top = self.store.knowledge.top_signatures(limit=5)
        self.assertEqual(top, (("w|E", 2),))

    def test_top_signatures_orders_by_occurrences(self) -> None:
        for _ in range(2):
            self.store.knowledge.record(role="w", succeeded=False, signature="common")
        self.store.knowledge.record(role="w", succeeded=False, signature="rare")
        top = self.store.knowledge.top_signatures(limit=5)
        self.assertEqual(top[0], ("common", 2))

    def test_lessons_require_a_body(self) -> None:
        with self.assertRaises(ValueError):
            self.store.knowledge.add_lesson(role="w", body="   ")

    def test_active_lesson_lookup_prefers_role_then_global(self) -> None:
        self.assertEqual(self.store.knowledge.active_lesson_for("worker"), "")
        self.store.knowledge.add_lesson(role="global", body="global lesson")
        self.assertEqual(self.store.knowledge.active_lesson_for("worker"), "global lesson")
        self.store.knowledge.add_lesson(role="worker", body="worker lesson")
        self.assertEqual(self.store.knowledge.active_lesson_for("worker"), "worker lesson")

    def test_retire_only_touches_lessons_with_enough_evidence(self) -> None:
        # One role per lesson so mark_applied (which credits the newest active lesson for
        # a role) targets exactly one lesson each.
        weak = self.store.knowledge.add_lesson(role="w1", body="not enough evidence yet")
        useless = self.store.knowledge.add_lesson(role="w2", body="applied often and never helped")
        helpful = self.store.knowledge.add_lesson(role="w3", body="actually worked")

        self.store.knowledge.mark_applied(role="w1", succeeded=False)
        for _ in range(5):
            self.store.knowledge.mark_applied(role="w2", succeeded=False)
        for _ in range(4):
            self.store.knowledge.mark_applied(role="w3", succeeded=False)
        for _ in range(2):
            self.store.knowledge.mark_applied(role="w3", succeeded=True)

        retired = self.store.knowledge.retire_ineffective_lessons(min_applications=5, max_success_rate=0.2)
        self.assertIn(useless, retired)
        self.assertNotIn(weak, retired)
        self.assertNotIn(helpful, retired)
        statuses = {lesson_id: status for lesson_id, _, _, status in self.store.knowledge.all_lessons()}
        self.assertEqual(statuses[useless], "retired")
        self.assertEqual(statuses[helpful], "active")
        self.assertEqual(statuses[weak], "active")

    def test_retiring_is_not_repeated_on_second_call(self) -> None:
        self.store.knowledge.add_lesson(role="w", body="never helped")
        for _ in range(5):
            self.store.knowledge.mark_applied(role="w", succeeded=False)
        first = self.store.knowledge.retire_ineffective_lessons(min_applications=5, max_success_rate=0.2)
        self.assertEqual(len(first), 1)
        self.assertEqual(
            self.store.knowledge.retire_ineffective_lessons(min_applications=5, max_success_rate=0.2), ()
        )

    def test_retired_lesson_stops_being_guidance(self) -> None:
        self.store.knowledge.add_lesson(role="w", body="never helped")
        for _ in range(5):
            self.store.knowledge.mark_applied(role="w", succeeded=False)
        self.assertEqual(self.store.knowledge.active_lesson_for("w"), "never helped")
        self.store.knowledge.retire_ineffective_lessons(min_applications=5, max_success_rate=0.2)
        self.assertEqual(self.store.knowledge.active_lesson_for("w"), "")

    def test_retirement_thresholds_validated(self) -> None:
        with self.assertRaises(ValueError):
            self.store.knowledge.retire_ineffective_lessons(min_applications=0, max_success_rate=0.5)
        with self.assertRaises(ValueError):
            self.store.knowledge.retire_ineffective_lessons(min_applications=1, max_success_rate=1.5)


class ApprovalTests(StoreBase):
    def test_principal_must_be_named(self) -> None:
        with self.assertRaises(ValueError):
            self.store.approvals.approve("t1", "hash", "  ")
        with self.assertRaises(ValueError):
            self.store.approvals.veto("t1", "hash", "  ")

    def test_approve_is_idempotent_per_principal(self) -> None:
        for _ in range(3):
            self.store.approvals.approve("t1", "hash-a", "alice")
        self.assertEqual(self.store.approvals.principals("t1", "hash-a"), ("alice",))

    def test_approvals_are_bound_to_definition_hash(self) -> None:
        self.store.approvals.approve("t1", "hash-a", "alice")
        self.assertEqual(self.store.approvals.principals("t1", "hash-b"), ())

    def test_vetoes_tracked_separately(self) -> None:
        self.store.approvals.approve("t1", "hash-a", "alice")
        self.store.approvals.veto("t1", "hash-a", "bob")
        self.assertEqual(self.store.approvals.principals("t1", "hash-a"), ("alice",))
        self.assertEqual(self.store.approvals.veto_principals("t1", "hash-a"), ("bob",))


class AuditChainTests(StoreBase):
    def test_chain_verifies_after_events(self) -> None:
        for i in range(5):
            self.store.audit.emit("test.event", f"subject-{i}", {"i": i})
        self.assertEqual(self.store.audit.verify_chain(), (True, ""))

    def test_each_event_links_to_the_previous_hash(self) -> None:
        self.store.audit.emit("a")
        self.store.audit.emit("b")
        rows = self.store.audit.rows()
        self.assertEqual(rows[0].prev_hash, "")
        self.assertEqual(rows[1].prev_hash, rows[0].event_hash)

    def test_edited_payload_detected(self) -> None:
        for i in range(3):
            self.store.audit.emit("evt", str(i))
        with self.store._conn:
            self.store._conn.execute("UPDATE audit_log SET payload = '{\"tampered\":1}' WHERE seq = 2")
        ok, problem = self.store.audit.verify_chain()
        self.assertFalse(ok)
        self.assertIn("seq 2", problem)

    def test_removed_row_detected(self) -> None:
        for i in range(3):
            self.store.audit.emit("evt", str(i))
        with self.store._conn:
            self.store._conn.execute("DELETE FROM audit_log WHERE seq = 2")
        ok, problem = self.store.audit.verify_chain()
        self.assertFalse(ok)
        self.assertIn("prev_hash broken", problem)

    def test_empty_chain_is_valid(self) -> None:
        self.assertEqual(self.store.audit.verify_chain(), (True, ""))


class CycleStateTests(StoreBase):
    def test_open_cycle_resets_consumption_and_advances_number(self) -> None:
        self.store.record_cycle_consumption(tokens=10, cost=4)
        number, tokens, cost = self.store.open_cycle()
        self.assertEqual(number, 1)
        self.assertEqual((tokens, cost), (0, 0))

    def test_consumption_accumulates_within_a_cycle(self) -> None:
        self.store.open_cycle()
        self.store.record_cycle_consumption(tokens=7, cost=3)
        self.store.record_cycle_consumption(tokens=3, cost=2)
        _, tokens, cost = self.store.cycle_state()
        self.assertEqual((tokens, cost), (10, 5))

    def test_cycle_number_persists_across_opens(self) -> None:
        for expected in (1, 2, 3):
            number, _, _ = self.store.open_cycle()
            self.assertEqual(number, expected)


class CountRowsTests(StoreBase):
    def test_counts_with_a_where_clause(self) -> None:
        self.store.tasks.upsert(self.envelope("a"))
        self.store.tasks.upsert(self.envelope("b"))
        self.assertEqual(count_rows(self.store, "tasks"), 2)
        self.assertEqual(count_rows(self.store, "tasks", "task_id = ?", ("a",)), 1)

    def test_unknown_table_refused(self) -> None:
        with self.assertRaises(ValueError):
            count_rows(self.store, "sqlite_master")


if __name__ == "__main__":
    unittest.main()
