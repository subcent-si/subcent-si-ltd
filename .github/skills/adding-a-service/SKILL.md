---
name: adding-a-service
description: Use when adding a new internal service module to the subcent_si_ltd package. Covers module layout, fail-closed configuration, tests, and guardrail compliance.
---

# Adding a Service Module

How to add a new internal service under [src/subcent_si_ltd/](../../src/subcent_si_ltd/)
while staying compliant with [AGENTS.md](../../AGENTS.md).

## When to use

- Adding a new capability/service (e.g., an integration, worker, or API client) to the
  package.

## Steps

1. **Branch.** Start from `origin/main` on `feature/<name>`. Never work on `main`.
2. **Module layout.** Create `src/subcent_si_ltd/<service>.py` (or a subpackage). Keep
   the standard library only — runtime `dependencies` must stay empty. If you believe a
   third-party package is unavoidable, stop and request human review first.
3. **Fail-closed configuration.** Read settings through helpers in `config.py`. New
   feature flags default to disabled; numeric limits default to the safest value. Add
   fields to `ServiceConfig` (frozen dataclass) rather than reading `os.environ` ad
   hoc.
4. **Type discipline.** The package is `mypy --strict`; annotate everything and keep
   `from __future__ import annotations` at the top, matching existing modules.
5. **Tests.** Create `tests/test_<service>.py` using `unittest`. Cover: happy path,
   disabled-by-default behavior, malformed/missing configuration fallbacks, and any
   failure mode where silent success would be harmful.
6. **Export deliberately.** Only add public symbols to `__all__` in the module or
   package `__init__.py`; internal helpers stay unexported.
7. **Verify before PR.** Run the full required verification block from AGENTS.md:
   unittest, ruff check + format --check, mypy, build, twine check.
8. **PR.** Fill in the pull request template completely; note explicitly that no
   runtime dependency and no network behavior were added.

## Anti-patterns

- Reading env vars directly instead of via `config.py` helpers.
- Defaulting a flag to enabled "for convenience".
- Catching broad exceptions and returning defaults on real errors (fail-open).
- Adding `requests`, `httpx`, or similar at runtime scope.
