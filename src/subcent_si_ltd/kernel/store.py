"""Durable, tamper-evident state for the autonomy kernel (standard-library SQLite).

Design rules that mirror the repository's fail-closed principles:

- The ledger and audit log are **append-only**; nothing in this module updates or
  deletes their rows. Facts come from what actually happened, never from an agent's
  self-report.
- Every audit event is chained with ``prev_hash``/``event_hash``, so removing, editing,
  or reordering a single row makes :meth:`AuditStore.verify_chain` fail.
- Approvals are bound to a task's ``definition_hash``: changing the task contract
  silently invalidates every human approval it carried.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .envelope import Outcome, RiskTier, TaskEnvelope, TaskState

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    definition_hash TEXT NOT NULL,
    goal TEXT NOT NULL,
    role TEXT NOT NULL,
    objective_id TEXT NOT NULL DEFAULT '',
    risk_tier INTEGER NOT NULL,
    dependencies TEXT NOT NULL DEFAULT '[]',
    max_attempts INTEGER NOT NULL DEFAULT 1,
    budget_tokens INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 100,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    tokens_consumed INTEGER NOT NULL DEFAULT 0,
    cost_consumed INTEGER NOT NULL DEFAULT 0,
    not_before_ms INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT NOT NULL DEFAULT '',
    updated_at_ms INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    outcome TEXT NOT NULL,
    error_class TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    tokens INTEGER NOT NULL DEFAULT 0,
    cost_microunit INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    guidance_applied INTEGER NOT NULL DEFAULT 0,
    ts_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_stats (
    role TEXT PRIMARY KEY,
    successes INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    last_error_class TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS signature_stats (
    signature TEXT PRIMARY KEY,
    occurrences INTEGER NOT NULL DEFAULT 0,
    last_detail TEXT NOT NULL DEFAULT '',
    last_ts_ms INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS lessons (
    lesson_id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at_ms INTEGER NOT NULL,
    applied_count INTEGER NOT NULL DEFAULT 0,
    applied_successes INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS approvals (
    task_id TEXT NOT NULL,
    definition_hash TEXT NOT NULL,
    principal TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    PRIMARY KEY (task_id, definition_hash, principal)
);
CREATE TABLE IF NOT EXISTS vetoes (
    task_id TEXT NOT NULL,
    definition_hash TEXT NOT NULL,
    principal TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    PRIMARY KEY (task_id, definition_hash, principal)
);
CREATE TABLE IF NOT EXISTS audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    ts_ms INTEGER NOT NULL,
    prev_hash TEXT NOT NULL DEFAULT '',
    event_hash TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cycle_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    cycle_no INTEGER NOT NULL DEFAULT 0,
    tokens_consumed INTEGER NOT NULL DEFAULT 0,
    cost_consumed INTEGER NOT NULL DEFAULT 0
);
"""


def _default_clock_ms() -> int:
    return int(time.time() * 1000)


class ConflictError(RuntimeError):
    """Raised when a write would silently overwrite an incompatible record."""


@dataclass(frozen=True)
class LedgerRow:
    """One recorded execution attempt (the atomic fact of the PDCA loop)."""

    id: int
    task_id: str
    attempt: int
    outcome: Outcome
    error_class: str
    detail: str
    tokens: int
    cost_microunit: int
    duration_ms: int
    guidance_applied: bool
    ts_ms: int


@dataclass(frozen=True)
class TaskRow:
    """Current persisted view of a task."""

    task_id: str
    definition_hash: str
    goal: str
    role: str
    objective_id: str
    risk_tier: RiskTier
    dependencies: tuple[str, ...]
    max_attempts: int
    budget_tokens: int
    priority: int
    state: TaskState
    attempts: int
    tokens_consumed: int
    cost_consumed: int
    not_before_ms: int
    lease_owner: str


@dataclass(frozen=True)
class AuditRow:
    """One audit event with its position in the hash chain."""

    seq: int
    event_type: str
    subject: str
    payload: str
    ts_ms: int
    prev_hash: str
    event_hash: str


@dataclass(frozen=True)
class RoleStats:
    """Per-role success/failure counters used for lesson induction."""

    role: str
    successes: int
    failures: int
    last_error_class: str


def _compute_event_hash(
    seq: int, event_type: str, subject: str, payload: str, ts_ms: int, prev_hash: str
) -> str:
    canonical = json.dumps(
        {
            "seq": seq,
            "event_type": event_type,
            "subject": subject,
            "payload": payload,
            "ts_ms": ts_ms,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class KernelStore:
    """Connection owner; exposes the individual stores as attributes."""

    def __init__(
        self,
        path: str | Path = ":memory:",
        *,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self.clock_ms = clock_ms or _default_clock_ms
        self._migrate()
        self.tasks = TaskStore(self)
        self.ledger = LedgerStore(self)
        self.knowledge = KnowledgeStore(self)
        self.approvals = ApprovalStore(self)
        self.audit = AuditStore(self)

    def close(self) -> None:
        self._conn.close()

    def _migrate(self) -> None:
        with self._conn:
            self._conn.executescript(_SCHEMA)
            row = self._conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            elif int(row["value"]) > SCHEMA_VERSION:
                raise ConflictError(
                    f"database schema version {row['value']} is newer than this build supports ({SCHEMA_VERSION})"
                )
            self._conn.execute("INSERT OR IGNORE INTO cycle_state (id, cycle_no) VALUES (1, 0)")

    def record_cycle_consumption(self, *, tokens: int, cost: int) -> None:
        """Persist consumption for the currently open cycle."""
        with self._conn:
            self._conn.execute(
                "UPDATE cycle_state SET tokens_consumed = tokens_consumed + ?, "
                "cost_consumed = cost_consumed + ? WHERE id = 1",
                (tokens, cost),
            )

    def open_cycle(self) -> tuple[int, int, int]:
        """Start a new cycle; returns ``(cycle_no, tokens_consumed, cost_consumed)``."""
        with self._conn:
            self._conn.execute(
                "UPDATE cycle_state SET cycle_no = cycle_no + 1, tokens_consumed = 0, cost_consumed = 0 WHERE id = 1"
            )
        row = self._conn.execute("SELECT * FROM cycle_state WHERE id = 1").fetchone()
        assert row is not None
        return int(row["cycle_no"]), int(row["tokens_consumed"]), int(row["cost_consumed"])

    def cycle_state(self) -> tuple[int, int, int]:
        row = self._conn.execute("SELECT * FROM cycle_state WHERE id = 1").fetchone()
        assert row is not None
        return int(row["cycle_no"]), int(row["tokens_consumed"]), int(row["cost_consumed"])


class TaskStore:
    """Task registry and state machine persistence."""

    def __init__(self, store: KernelStore) -> None:
        self._store = store
        self._conn = store._conn

    def upsert(self, envelope: TaskEnvelope) -> bool:
        """Insert a task; identical re-registration is idempotent.

        A *different* definition for an existing ``task_id`` always raises — silently
        replacing the contract of in-flight or finished work would invalidate approvals
        and audits without anyone noticing.
        """
        row = self._conn.execute(
            "SELECT definition_hash FROM tasks WHERE task_id = ?", (envelope.task_id,)
        ).fetchone()
        if row is not None:
            if str(row["definition_hash"]) != envelope.definition_hash:
                raise ConflictError(
                    f"task {envelope.task_id!r} already registered with a different definition hash "
                    f"({row['definition_hash'][:12]}... != {envelope.definition_hash[:12]}...)"
                )
            return False
        with self._conn:
            self._conn.execute(
                "INSERT INTO tasks (task_id, definition_hash, goal, role, objective_id, risk_tier, dependencies, "
                "max_attempts, budget_tokens, priority, state, updated_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    envelope.task_id,
                    envelope.definition_hash,
                    envelope.goal,
                    envelope.role,
                    envelope.objective_id,
                    int(envelope.risk_tier),
                    json.dumps(sorted(envelope.dependencies)),
                    envelope.max_attempts,
                    envelope.budget_tokens,
                    envelope.priority,
                    TaskState.PENDING.value,
                    self._store.clock_ms(),
                ),
            )
        return True

    def get(self, task_id: str) -> TaskRow | None:
        row = self._conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        return _task_row_from_db(row)

    def all_tasks(self) -> tuple[TaskRow, ...]:
        rows = self._conn.execute("SELECT * FROM tasks ORDER BY task_id").fetchall()
        return tuple(_task_row_from_db(row) for row in rows)

    def states(self) -> dict[str, TaskState]:
        rows = self._conn.execute("SELECT task_id, state FROM tasks").fetchall()
        return {str(row["task_id"]): TaskState.from_value(str(row["state"])) for row in rows}

    def set_state(self, task_id: str, target: TaskState) -> None:
        """Persist a lifecycle transition (validity is enforced by the caller/engine)."""
        with self._conn:
            cur = self._conn.execute(
                "UPDATE tasks SET state = ?, updated_at_ms = ? WHERE task_id = ?",
                (target.value, self._store.clock_ms(), task_id),
            )
        if cur.rowcount == 0:
            raise ConflictError(f"unknown task {task_id!r}")

    def begin_attempt(self, task_id: str, lease_owner: str) -> int:
        """Atomically increment the attempt counter and take the lease; returns attempt number."""
        with self._conn:
            cur = self._conn.execute(
                "UPDATE tasks SET attempts = attempts + 1, lease_owner = ?, updated_at_ms = ? WHERE task_id = ?",
                (lease_owner, self._store.clock_ms(), task_id),
            )
            if cur.rowcount == 0:
                raise ConflictError(f"unknown task {task_id!r}")
        row = self._conn.execute("SELECT attempts FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        assert row is not None
        return int(row["attempts"])

    def release_lease(self, task_id: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE tasks SET lease_owner = '', updated_at_ms = ? WHERE task_id = ?",
                (self._store.clock_ms(), task_id),
            )

    def set_not_before(self, task_id: str, when_ms: int) -> None:
        if when_ms < 0:
            raise ValueError("not_before_ms must be >= 0")
        with self._conn:
            self._conn.execute(
                "UPDATE tasks SET not_before_ms = ?, updated_at_ms = ? WHERE task_id = ?",
                (when_ms, self._store.clock_ms(), task_id),
            )

    def add_consumption(self, task_id: str, *, tokens: int, cost: int) -> None:
        if tokens < 0 or cost < 0:
            raise ValueError("consumption must be >= 0")
        with self._conn:
            self._conn.execute(
                "UPDATE tasks SET tokens_consumed = tokens_consumed + ?, cost_consumed = cost_consumed + ?, "
                "updated_at_ms = ? WHERE task_id = ?",
                (tokens, cost, self._store.clock_ms(), task_id),
            )

    def cancel_pending(self) -> int:
        """Kill-switch helper: cancel everything not yet running; returns affected count."""
        with self._conn:
            cur = self._conn.execute(
                "UPDATE tasks SET state = ?, updated_at_ms = ? WHERE state IN (?, ?, ?)",
                (
                    TaskState.CANCELLED.value,
                    self._store.clock_ms(),
                    TaskState.PENDING.value,
                    TaskState.READY.value,
                    TaskState.RETRY_WAIT.value,
                ),
            )
        return int(cur.rowcount)


def _task_row_from_db(row: sqlite3.Row) -> TaskRow:
    return TaskRow(
        task_id=str(row["task_id"]),
        definition_hash=str(row["definition_hash"]),
        goal=str(row["goal"]),
        role=str(row["role"]),
        objective_id=str(row["objective_id"]),
        risk_tier=RiskTier.from_rank(int(row["risk_tier"])),
        dependencies=tuple(json.loads(str(row["dependencies"]))),
        max_attempts=int(row["max_attempts"]),
        budget_tokens=int(row["budget_tokens"]),
        priority=int(row["priority"]),
        state=TaskState.from_value(str(row["state"])),
        attempts=int(row["attempts"]),
        tokens_consumed=int(row["tokens_consumed"]),
        cost_consumed=int(row["cost_consumed"]),
        not_before_ms=int(row["not_before_ms"]),
        lease_owner=str(row["lease_owner"]),
    )


class LedgerStore:
    """Append-only record of execution attempts."""

    def __init__(self, store: KernelStore) -> None:
        self._store = store
        self._conn = store._conn

    def append(
        self,
        *,
        task_id: str,
        attempt: int,
        outcome: Outcome,
        error_class: str = "",
        detail: str = "",
        tokens: int = 0,
        cost_microunit: int = 0,
        duration_ms: int = 0,
        guidance_applied: bool = False,
    ) -> int:
        if attempt < 1:
            raise ValueError("attempt must be >= 1")
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO ledger (task_id, attempt, outcome, error_class, detail, tokens, cost_microunit, "
                "duration_ms, guidance_applied, ts_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task_id,
                    attempt,
                    outcome.value,
                    error_class,
                    detail,
                    tokens,
                    cost_microunit,
                    duration_ms,
                    1 if guidance_applied else 0,
                    self._store.clock_ms(),
                ),
            )
        return int(cur.lastrowid or 0)

    def rows(self, task_id: str | None = None) -> tuple[LedgerRow, ...]:
        if task_id is None:
            rows = self._conn.execute("SELECT * FROM ledger ORDER BY id").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM ledger WHERE task_id = ? ORDER BY id", (task_id,)
            ).fetchall()
        return tuple(
            LedgerRow(
                id=int(row["id"]),
                task_id=str(row["task_id"]),
                attempt=int(row["attempt"]),
                outcome=Outcome.from_value(str(row["outcome"])),
                error_class=str(row["error_class"]),
                detail=str(row["detail"]),
                tokens=int(row["tokens"]),
                cost_microunit=int(row["cost_microunit"]),
                duration_ms=int(row["duration_ms"]),
                guidance_applied=bool(row["guidance_applied"]),
                ts_ms=int(row["ts_ms"]),
            )
            for row in rows
        )


class KnowledgeStore:
    """Per-role and per-signature outcome statistics (facts from the ledger)."""

    def __init__(self, store: KernelStore) -> None:
        self._store = store
        self._conn = store._conn

    def record(
        self,
        *,
        role: str,
        succeeded: bool,
        error_class: str = "",
        signature: str = "",
        detail: str = "",
    ) -> None:
        now = self._store.clock_ms()
        with self._conn:
            # The counter row is created on first sight of the role; every later attempt
            # for that role must update it rather than trip the PRIMARY KEY.
            self._conn.execute(
                "INSERT INTO knowledge_stats (role, successes, failures, last_error_class) VALUES (?, 0, 0, '') "
                "ON CONFLICT(role) DO NOTHING",
                (role,),
            )
            if succeeded:
                self._conn.execute(
                    "UPDATE knowledge_stats SET successes = successes + 1 WHERE role = ?", (role,)
                )
            else:
                self._conn.execute(
                    "UPDATE knowledge_stats SET failures = failures + 1, last_error_class = ? WHERE role = ?",
                    (error_class, role),
                )
            if signature:
                self._conn.execute(
                    "INSERT INTO signature_stats (signature, occurrences, last_detail, last_ts_ms) "
                    "VALUES (?, 1, ?, ?) ON CONFLICT(signature) DO UPDATE SET "
                    "occurrences = occurrences + 1, last_detail = excluded.last_detail, last_ts_ms = excluded.last_ts_ms",
                    (signature, detail, now),
                )

    def role_stats(self, role: str) -> RoleStats | None:
        row = self._conn.execute("SELECT * FROM knowledge_stats WHERE role = ?", (role,)).fetchone()
        if row is None:
            return None
        return RoleStats(
            role=str(row["role"]),
            successes=int(row["successes"]),
            failures=int(row["failures"]),
            last_error_class=str(row["last_error_class"]),
        )

    def top_signatures(self, limit: int = 3) -> tuple[tuple[str, int], ...]:
        rows = self._conn.execute(
            "SELECT signature, occurrences FROM signature_stats ORDER BY occurrences DESC, signature LIMIT ?",
            (max(1, limit),),
        ).fetchall()
        return tuple((str(row["signature"]), int(row["occurrences"])) for row in rows)

    def add_lesson(self, *, role: str, body: str) -> int:
        clean = body.strip()
        if not clean:
            raise ValueError("lesson body must be non-empty")
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO lessons (role, body, created_at_ms) VALUES (?, ?, ?)",
                (role, clean, self._store.clock_ms()),
            )
        return int(cur.lastrowid or 0)

    def active_lesson_for(self, role: str) -> str:
        row = self._conn.execute(
            "SELECT body FROM lessons WHERE role IN (?, 'global') AND status = 'active' ORDER BY lesson_id DESC LIMIT 1",
            (role,),
        ).fetchone()
        return "" if row is None else str(row["body"])

    def all_lessons(self) -> tuple[tuple[int, str, str, str], ...]:
        rows = self._conn.execute(
            "SELECT lesson_id, role, body, status FROM lessons ORDER BY lesson_id"
        ).fetchall()
        return tuple((int(r["lesson_id"]), str(r["role"]), str(r["body"]), str(r["status"])) for r in rows)

    def mark_applied(self, *, role: str, succeeded: bool) -> None:
        """Credit the most recent active lesson for ``role`` with this outcome."""
        row = self._conn.execute(
            "SELECT lesson_id FROM lessons WHERE role IN (?, 'global') AND status = 'active' "
            "ORDER BY lesson_id DESC LIMIT 1",
            (role,),
        ).fetchone()
        if row is None:
            return
        with self._conn:
            self._conn.execute(
                "UPDATE lessons SET applied_count = applied_count + 1, "
                "applied_successes = applied_successes + ? WHERE lesson_id = ?",
                (1 if succeeded else 0, int(row["lesson_id"])),
            )

    def retire_ineffective_lessons(
        self, *, min_applications: int, max_success_rate: float
    ) -> tuple[int, ...]:
        """Retire lessons that were applied enough times to judge and never helped.

        Returns the retired lesson ids. Lessons with too little evidence are kept —
        inactivity must not be mistaken for ineffectiveness.
        """
        if min_applications < 1 or max_success_rate < 0 or max_success_rate > 1:
            raise ValueError("invalid retirement thresholds")
        rows = self._conn.execute(
            "SELECT lesson_id, applied_count, applied_successes FROM lessons WHERE status = 'active'"
        ).fetchall()
        retired: list[int] = []
        with self._conn:
            for row in rows:
                applied = int(row["applied_count"])
                successes = int(row["applied_successes"])
                if applied >= min_applications and (successes / applied) <= max_success_rate:
                    self._conn.execute(
                        "UPDATE lessons SET status = 'retired' WHERE lesson_id = ?",
                        (int(row["lesson_id"]),),
                    )
                    retired.append(int(row["lesson_id"]))
        return tuple(retired)


class ApprovalStore:
    """Human approvals and vetoes, bound to a task's definition hash."""

    def __init__(self, store: KernelStore) -> None:
        self._store = store
        self._conn = store._conn

    def approve(self, task_id: str, definition_hash: str, principal: str) -> None:
        if not principal.strip():
            raise ValueError("principal must be non-empty")
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO approvals (task_id, definition_hash, principal, ts_ms) VALUES (?, ?, ?, ?)",
                (task_id, definition_hash, principal.strip(), self._store.clock_ms()),
            )

    def veto(self, task_id: str, definition_hash: str, principal: str) -> None:
        if not principal.strip():
            raise ValueError("principal must be non-empty")
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO vetoes (task_id, definition_hash, principal, ts_ms) VALUES (?, ?, ?, ?)",
                (task_id, definition_hash, principal.strip(), self._store.clock_ms()),
            )

    def principals(self, task_id: str, definition_hash: str) -> tuple[str, ...]:
        rows = self._conn.execute(
            "SELECT principal FROM approvals WHERE task_id = ? AND definition_hash = ?",
            (task_id, definition_hash),
        ).fetchall()
        return tuple(sorted(str(row["principal"]) for row in rows))

    def veto_principals(self, task_id: str, definition_hash: str) -> tuple[str, ...]:
        rows = self._conn.execute(
            "SELECT principal FROM vetoes WHERE task_id = ? AND definition_hash = ?",
            (task_id, definition_hash),
        ).fetchall()
        return tuple(sorted(str(row["principal"]) for row in rows))


class AuditStore:
    """Hash-chained audit log; :meth:`verify_chain` detects any tampering."""

    def __init__(self, store: KernelStore) -> None:
        self._store = store
        self._conn = store._conn

    def emit(self, event_type: str, subject: str = "", payload: dict[str, object] | None = None) -> int:
        body = json.dumps(payload or {}, sort_keys=True, separators=(",", ":"))
        now = self._store.clock_ms()
        with self._conn:
            last = self._conn.execute("SELECT event_hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
            prev_hash = "" if last is None else str(last["event_hash"])
            cur = self._conn.execute(
                "INSERT INTO audit_log (event_type, subject, payload, ts_ms, prev_hash) VALUES (?, ?, ?, ?, ?)",
                (event_type, subject, body, now, prev_hash),
            )
            seq = int(cur.lastrowid or 0)
            event_hash = _compute_event_hash(seq, event_type, subject, body, now, prev_hash)
            self._conn.execute("UPDATE audit_log SET event_hash = ? WHERE seq = ?", (event_hash, seq))
        return seq

    def rows(self) -> tuple[AuditRow, ...]:
        rows = self._conn.execute("SELECT * FROM audit_log ORDER BY seq").fetchall()
        return tuple(
            AuditRow(
                seq=int(row["seq"]),
                event_type=str(row["event_type"]),
                subject=str(row["subject"]),
                payload=str(row["payload"]),
                ts_ms=int(row["ts_ms"]),
                prev_hash=str(row["prev_hash"]),
                event_hash=str(row["event_hash"]),
            )
            for row in rows
        )

    def verify_chain(self) -> tuple[bool, str]:
        """Recompute the chain; on mismatch report the first offending sequence."""
        previous = ""
        for row in self.rows():
            if row.prev_hash != previous:
                return False, f"seq {row.seq}: prev_hash broken"
            expected = _compute_event_hash(
                row.seq, row.event_type, row.subject, row.payload, row.ts_ms, row.prev_hash
            )
            if row.event_hash != expected:
                return False, f"seq {row.seq}: event_hash mismatch"
            previous = row.event_hash
        return True, ""


def count_rows(store: "KernelStore", table: str, where: str = "", params: Iterable[object] = ()) -> int:
    """Count rows in an allowlisted table without loading them.

    The table name is allowlisted (never interpolated from user input) so the f-string
    stays injection-safe; used by metrics where a SQL ``COUNT`` beats fetching every row.
    """
    allowed = {
        "tasks",
        "ledger",
        "knowledge_stats",
        "signature_stats",
        "lessons",
        "approvals",
        "vetoes",
        "audit_log",
    }
    if table not in allowed:
        raise ValueError(f"unknown table {table!r}")
    sql = f"SELECT COUNT(*) FROM {table}"  # noqa: S608 - table name is allowlisted above
    if where:
        sql += f" WHERE {where}"
    row = store._conn.execute(sql, tuple(params)).fetchone()
    assert row is not None
    return int(row[0])


def _json_dumps(value: object) -> str:
    """Serialize a value for the JSON columns with the store's canonical encoding."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _json_loads(raw: str) -> object:
    """Parse a JSON column value; callers treat the result as untrusted structure."""
    return json.loads(raw)


def _row_to_dict(row: sqlite3.Row) -> dict[str, object]:
    """Convert a sqlite3.Row to a plain dict (JSON columns stay as raw strings)."""
    return {key: row[key] for key in row.keys()}


def _insert_row(
    conn: sqlite3.Connection,
    table: str,
    values: dict[str, object],
    *,
    on_conflict: str = "",
) -> None:
    """Insert one row into an allowlisted table with parameter-bound values.

    The table name is allowlisted (never interpolated from user input) so the f-string
    stays injection-safe; every value is bound as a parameter. ``on_conflict`` is a
    fixed SQL fragment such as ``"DO NOTHING"`` or ``"DO UPDATE SET ..."``.
    """
    allowed = {
        "tasks",
        "ledger",
        "knowledge_stats",
        "signature_stats",
        "lessons",
        "approvals",
        "vetoes",
        "audit_log",
    }
    if table not in allowed:
        raise ValueError(f"unknown table {table!r}")
    columns = list(values)
    placeholders = ", ".join("?" for _ in columns)
    sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
    if on_conflict:
        sql += f" ON CONFLICT {on_conflict}"
    conn.execute(sql, tuple(values[column] for column in columns))


def _update_row(
    conn: sqlite3.Connection,
    table: str,
    row_id: int,
    values: dict[str, object],
) -> None:
    """Update one row by primary key in an allowlisted table (parameter-bound)."""
    allowed = {
        "tasks",
        "ledger",
        "knowledge_stats",
        "signature_stats",
        "lessons",
        "approvals",
        "vetoes",
        "audit_log",
    }
    if table not in allowed:
        raise ValueError(f"unknown table {table!r}")
    if not values:
        return
    assignments = ", ".join(f"{column} = ?" for column in values)
    sql = f"UPDATE {table} SET {assignments} WHERE id = ?"
    conn.execute(sql, tuple(values.values()) + (row_id,))


def _fetch_all(
    conn: sqlite3.Connection,
    table: str,
    where: str = "",
    params: Sequence[object] = (),
    order_by: str = "",
) -> list[dict[str, object]]:
    """Fetch rows from an allowlisted table as plain dicts (parameter-bound)."""
    allowed = {
        "tasks",
        "ledger",
        "knowledge_stats",
        "signature_stats",
        "lessons",
        "approvals",
        "vetoes",
        "audit_log",
    }
    if table not in allowed:
        raise ValueError(f"unknown table {table!r}")
    sql = f"SELECT * FROM {table}"
    if where:
        sql += f" WHERE {where}"
    if order_by:
        sql += f" ORDER BY {order_by}"
    return [_row_to_dict(row) for row in conn.execute(sql, tuple(params))]


def _fetch_one(
    conn: sqlite3.Connection,
    table: str,
    where: str,
    params: Sequence[object] = (),
) -> dict[str, object] | None:
    """Fetch a single row from an allowlisted table as a plain dict."""
    rows = _fetch_all(conn, table, where, params, order_by="id DESC")
    return rows[0] if rows else None
