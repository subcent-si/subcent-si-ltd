# subcent-si-ltd

Subcent SI Ltd. internal services package.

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
