---
name: reviewing-prs
description: Use when reviewing a pull request in this repository, especially an agent-authored one. Enforces the merge gate, fail-closed principles, and supply-chain rules before approval or merge.
---

# Reviewing PRs

Review checklist for this repo's CI-enforced merge gate (see [AGENTS.md](../../AGENTS.md)).

## When to use

- A PR was opened by an AI agent or a human and needs review/merge.
- Deciding whether a change may land on `main`.

## Steps

1. **Gate first, opinion second.** Confirm every required status check is green via
   `gh pr checks <number>`. Never merge with a red or pending check — the checks are
   the merge gate because branch protection requires zero approving reviews (solo
   maintainer, revert-based review model).
2. **Verify the PR template is honest.** The Tests section must show real command
   output or explain any unchecked item. If claims of "tests pass" lack evidence,
   re-run locally: `python -m unittest discover -s tests -v`, `ruff check .`,
   `ruff format --check .`, `mypy`.
3. **Supply-chain audit.** Diff `pyproject.toml` and any lockfiles: runtime
   `dependencies` must stay empty; new tools may only enter the `dev` extra. Reject
   embedded secrets, tokens, or new outbound network behavior.
4. **Behavior-change rule.** Every behavior change needs a focused test that would
   fail without the change. No tests + changed behavior = request changes.
5. **Fail-closed check.** New configuration must default to disabled/safe. New error
   paths must not silently swallow failures.
6. **Scope check.** The diff should match the stated Purpose. Flag unrelated edits,
   deleted files, or CI/branch-protection changes without explicit authorization.
7. **Rollback sanity.** A one-sentence rollback plan must exist; prefer revertible
   squash merges.

## Merge

- Squash-merge only after all checks pass and conversation is resolved.
- If a problem is found post-merge, revert via a follow-up PR — never force-push or
  rewrite `main`.
