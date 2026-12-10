# subcent-si-ltd

Subcent SI Ltd. internal services package.

The core of the package is the **autonomy kernel** (`subcent_si_ltd.kernel`): a
standard-library-only orchestration engine that runs agent work through a PDCA loop
under explicit governance. It performs no I/O beyond SQLite and never talks to a
model — real work happens behind `ExecutorPort`, injected by the deployment.

## Package layout

```text
src/subcent_si_ltd/
├── config.py          # fail-closed, environment-backed configuration
└── kernel/
    ├── envelope.py    # vocabulary: TaskEnvelope, TaskState, RiskTier, Outcome
    ├── clock.py       # deterministic time (FakeClock makes cycles replayable)
    ├── dag.py         # task graph validation and ready-set computation
    ├── store.py       # append-only, hash-chained SQLite state
    ├── policy.py      # governance: the only place that says "may run"
    ├── knowledge.py   # lessons induced from recorded failures
    ├── engine.py      # the PDCA orchestration loop
    ├── objectives.py  # objective → initiative → task declaration layer
    ├── metrics.py     # company metrics derived from the ledger
    └── ports.py       # ExecutorPort: the seam to anything that does real work
```

Each layer depends only on the layers below it, and every ambiguity resolves to the
most restrictive interpretation (fail-closed). See
[docs/architecture.md](docs/architecture.md) for the full architecture: module
layering, the task lifecycle state machine, the PDCA cycle, the governance model,
and configuration.

## AI-Driven Development Guardrails

This repository enforces a fail-closed, CI-gated workflow for autonomous agents:

- [AGENTS.md](AGENTS.md) — required workflow, forbidden operations, and stopping rules.
- [.github/workflows/ci.yml](.github/workflows/ci.yml) — required status checks
  (unittest matrix, ruff, mypy, build+twine, packaging golden path).
- [.github/scripts/apply_branch_protection.sh](.github/scripts/apply_branch_protection.sh) —
  applies the merge gate (`enforce_admins`, no force push/deletion, zero self-review
  with check-based gating). Run once per repo: `bash .github/scripts/apply_branch_protection.sh`.
- Issue/PR templates under [.github/](.github/) and agent skills under
  [.github/skills/](.github/skills/).
- [tests/test_repository_guardrails.py](tests/test_repository_guardrails.py) keeps the
  CI job names, branch-protection contexts, docs, and skills in sync.

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

python -m unittest discover -s tests -v
ruff check .
ruff format --check .
mypy
```
