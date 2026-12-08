# Agent Operations

This repository is designed for autonomous, AI-assisted development with a CI-enforced
merge gate and asynchronous human review. Agents must keep every change isolated from
`main` and preserve the fail-closed project principles.

## Review model (solo maintainer)

GitHub rejects self-review, so branch protection requires **zero approving reviews**;
the merge gate is the full list of required status checks (unittest matrix, ruff, mypy,
build+twine) plus `enforce_admins`, no force push, and no deletions. The maintainer
reviews merged code asynchronously on `main` and reverts via a follow-up PR when needed.
Releases remain human-only.

## Required workflow

1. Start from `origin/main` on a `feature/<name>`, `fix/<name>`, or `docs/<name>` branch.
2. Read the issue acceptance criteria and existing tests before editing.
3. Add or update a focused unit test for every behavior change.
4. Implement the smallest complete change.
5. Run local verification before opening a PR.
6. Open a PR targeting `origin/main`. Merge (squash) only after every required status
   check is green; never commit or push to `main` directly, and never merge with a red
   or pending check.

## Required verification

```bash
python -m unittest discover -s tests -v
ruff check .
ruff format --check .
mypy
python -m build
python -m twine check dist/*
```

Do not claim completion while any required check is failing.

## Forbidden operations

- Direct commit or push to `main`
- Force push or branch deletion
- Release, package publication, or production deployment
- Runtime dependency changes (the runtime `dependencies` list stays empty by design;
  tooling belongs in the `dev` extra)
- Secret or credential creation
- Changing branch protection or CI policy without explicit authorization
- Network calls that modify external resources
- Deleting files outside the task's explicit scope

## Fail-closed stopping rules

Stop and request human review if:

- a required check fails and cannot be reproduced or corrected safely
- security, policy, or branch-protection behavior is ambiguous
- the change may break API compatibility
- an implementation requires a runtime dependency
- configuration or data-integrity invariants cannot be verified

## Skills

Repository-level agent skills live under [.github/skills/](.github/skills/). Load the
skill that matches the task before starting:

- [reviewing-prs](.github/skills/reviewing-prs/SKILL.md) — checklist for reviewing an
  agent-authored PR against this repo's merge gate.
- [adding-a-service](.github/skills/adding-a-service/SKILL.md) — how to add a new
  internal service module with tests and guardrail compliance.
