# Architecture

This document describes the structure of the `subcent_si_ltd` package: what the
autonomy kernel is, how its modules layer, and the invariants that hold across it.

## Design principles

The package is built around three rules that show up in every module:

1. **Fail-closed.** Ambiguity always resolves to the most restrictive interpretation:
   an unrecognised risk declaration becomes `IRREVERSIBLE`, an empty role allowlist
   means *nobody* may act, an unset budget means *no money granted* (not unlimited),
   and a rate with no evidence reports `0.0` (not `1.0`).
2. **Standard library only.** The runtime `dependencies` list stays empty by design.
   The kernel is pure Python over SQLite; anything that performs real work (an LLM
   call, a shell, an HTTP client) lives behind `ExecutorPort` in the deployment.
3. **Durable state over in-memory hopes.** Every orchestration decision is derived
   from the append-only ledger and task registry, never from what the engine
   "remembers". Facts come from what actually happened, not from an agent's
   self-report.

## Module layering

Each layer depends only on the layers above it (lower layers never import higher
ones):

```mermaid
flowchart TD
    subgraph L7["Outcomes and reporting"]
        objectives["objectives.py<br/>objective → initiative → task"]
        metrics["metrics.py<br/>CompanyMetrics, derived from the ledger"]
    end
    subgraph L6["Orchestration"]
        engine["engine.py<br/>OrchestrationEngine — the PDCA loop"]
    end
    subgraph L5["Learning"]
        knowledge["knowledge.py<br/>KnowledgeService — lessons from failures"]
    end
    subgraph L4["Governance"]
        policy["policy.py<br/>GovernancePolicy — the only 'may run' decision"]
    end
    subgraph L3["Durable state"]
        store["store.py<br/>KernelStore — append-only, hash-chained SQLite"]
    end
    subgraph L2["Determinism"]
        clock["clock.py<br/>Clock / FakeClock"]
        dag["dag.py<br/>TaskGraph validation and ready-set"]
    end
    subgraph L1["Vocabulary"]
        envelope["envelope.py<br/>TaskEnvelope, TaskState, RiskTier, Outcome"]
    end
    ports["ports.py<br/>ExecutorPort — the seam to real work"]
    config["config.py<br/>fail-closed environment configuration"]

    L7 --> L6 --> L5 --> L4 --> L3 --> L2 --> L1
    engine -.-> ports
    engine -.-> config
    policy -.-> config
```

| Module | Responsibility | Key types |
| --- | --- | --- |
| [envelope.py](../src/subcent_si_ltd/kernel/envelope.py) | Vocabulary: task identity, lifecycle states, risk tiers, executor verdicts. Every task declares its blast radius *before* any policy decision. | `TaskEnvelope`, `TaskState`, `RiskTier`, `Outcome`, `AttemptResult` |
| [clock.py](../src/subcent_si_ltd/kernel/clock.py) | Time sources. All time-dependent decisions flow through one `Clock`, so a whole PDCA cycle replays deterministically with `FakeClock`. | `Clock`, `SystemClock`, `FakeClock`, `backoff_ms` |
| [dag.py](../src/subcent_si_ltd/kernel/dag.py) | Dependency graph validation and ready-set computation. Rejects unknown, self-referential, and cyclic dependencies before anything runs. | `TaskGraph`, `InvalidGraph` |
| [store.py](../src/subcent_si_ltd/kernel/store.py) | Durable, tamper-evident state in standard-library SQLite. Append-only ledger and audit log; audit events are hash-chained (`prev_hash`/`event_hash`). | `KernelStore`, `TaskStore`, `LedgerStore`, `AuditStore`, `ApprovalStore`, `KnowledgeStore` |
| [policy.py](../src/subcent_si_ltd/kernel/policy.py) | Human sovereignty: the only place that decides whether a task may run. Ceiling check + human gate with quorum and veto. | `GovernancePolicy`, `Decision`, `PolicyDecision` |
| [knowledge.py](../src/subcent_si_ltd/kernel/knowledge.py) | The "Act" half of PDCA: induces lessons statistically from recorded failures and retires ones that never helped. | `KnowledgeService`, `Lesson` |
| [engine.py](../src/subcent_si_ltd/kernel/engine.py) | The PDCA loop that drives everything else. Re-reads durable state each cycle; records every verdict as an audit event. | `OrchestrationEngine`, `CycleReport`, `TaskDisposition` |
| [objectives.py](../src/subcent_si_ltd/kernel/objectives.py) | Company-level declaration layer: objective → initiative → task, with fail-closed rollup. | `Objective`, `Initiative`, `ObjectiveTree`, `ObjectiveState` |
| [metrics.py](../src/subcent_si_ltd/kernel/metrics.py) | Operating metrics derived from the ledger — never accepted from an agent's self-report. | `CompanyMetrics`, `RoleMetric`, `GuidanceEffectiveness`, `ObjectiveProgress` |
| [ports.py](../src/subcent_si_ltd/kernel/ports.py) | The single seam between the kernel and anything that performs real work. | `ExecutorPort`, `classify_exception` |
| [config.py](../src/subcent_si_ltd/config.py) | Environment-backed configuration. Everything is disabled unless explicitly enabled. | `ServiceConfig`, `KernelConfig`, `GovernanceConfig` |

## Task lifecycle

Every unit of agent work is a `TaskEnvelope` moving through an explicit state machine
([envelope.py](../src/subcent_si_ltd/kernel/envelope.py) enforces the legal
transitions):

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> READY
    READY --> RUNNING
    RUNNING --> CHECKING
    CHECKING --> SUCCEEDED
    CHECKING --> RETRY_WAIT
    RUNNING --> RETRY_WAIT
    RETRY_WAIT --> READY
    PENDING --> BLOCKED
    READY --> BLOCKED
    BLOCKED --> READY
    PENDING --> ESCALATED
    RUNNING --> ESCALATED
    CHECKING --> ESCALATED
    PENDING --> CANCELLED
    SUCCEEDED --> [*]
    FAILED --> [*]
    ESCALATED --> [*]
    CANCELLED --> [*]
```

Notes:

- `SUCCEEDED` is only reachable via `RUNNING → CHECKING → SUCCEEDED`: success
  requires having actually run.
- Every non-terminal state can reach `ESCALATED`, so governance can always refuse
  work it has not started. Terminal states stay terminal.
- `RETRY_WAIT` uses persisted `not_before_ms` (through the injected `Clock`) rather
  than sleeping in-process, so retry schedules survive restarts and replay.

## The PDCA cycle

[engine.py](../src/subcent_si_ltd/kernel/engine.py) is the only place that *drives*
work. Each cycle:

1. **Plan** — recompute the ready set from durable task state via `TaskGraph`;
   a disabled kernel refuses *before* mutating state.
2. **Do** — policy decides before execution; `REQUIRE_HUMAN` parks a task in
   `BLOCKED` (a later approval unblocks it), `DENIED` escalates. Execution requires
   a positive token budget from configuration.
3. **Check** — the executor verdict is classified (`classify_exception` never maps
   an error to `SUCCESS`) and appended to the ledger.
4. **Act** — failures feed `KnowledgeService`, which induces lessons once a
   `(role, error_class)` signature repeats enough times and retires lessons that
   were applied often enough to judge and never helped.

## Governance model

[policy.py](../src/subcent_si_ltd/kernel/policy.py) applies two independent brakes,
in order, and both must agree:

1. **Ceiling** — the task's declared `RiskTier` must fit inside the granted ceiling,
   and the acting role must be explicitly allowlisted. An empty allowlist means
   *nobody* may act (it never means "everyone").
2. **Human gate** — tiers listed in `human_gate_tiers` additionally require a human
   approval bound to the task's `definition_hash`, satisfying quorum weight, with no
   veto on record.

Approvals are bound to `definition_hash`, so changing the task contract silently
invalidates every human approval it carried. Anything ambiguous resolves to `DENIED`
with a reason string written into the audit log.

## Durable state and tamper evidence

[store.py](../src/subcent_si_ltd/kernel/store.py) keeps everything in one SQLite
database:

- The **ledger** and **audit log** are append-only; nothing updates or deletes their
  rows.
- Every audit event is chained with `prev_hash`/`event_hash`, so removing, editing,
  or reordering a single row makes `AuditStore.verify_chain` fail.
- The task registry tracks state, attempt counts, leases, and consumption; leases and
  `not_before_ms` make the loop safe across restarts.

## Determinism and testability

- `FakeClock` makes a whole cycle replayable: the same input yields byte-identical
  ledger and audit rows. The kernel never moves time forward on its own.
- `TaskGraph.ready_set` is a pure function of task state, so dispatch order is
  reproducible.
- Metrics are read-only and deterministic: the same durable state always yields an
  identical report.

## Configuration

All configuration is environment-backed and fail-closed
([config.py](../src/subcent_si_ltd/config.py)):

| Prefix | Config | Notes |
| --- | --- | --- |
| `SUBCENT_` | `ServiceConfig` | `ENABLED` defaults to false; `MAX_RETRIES` defaults to 0. |
| `SUBCENT_KERNEL_` | `KernelConfig` | Disabled unless `ENABLED` is on; unset budgets mean "no money granted". |
| `SUBCENT_GOV_` | `GovernanceConfig` | Empty `ALLOWED_ROLES` means no role may act; `HUMAN_GATE_TIERS` defaults to gating every non-read-only tier. |

## Adding a new service module

New internal service modules follow the same pattern: fail-closed configuration in
[config.py](../src/subcent_si_ltd/config.py), focused unit tests under
[tests/](../tests/), and no runtime dependencies. See the
[adding-a-service](../.github/skills/adding-a-service/SKILL.md) skill for the full
checklist.