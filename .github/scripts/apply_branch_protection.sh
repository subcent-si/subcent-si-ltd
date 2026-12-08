#!/usr/bin/env bash
set -euo pipefail

repository="${1:-}"
branch="${2:-main}"

if [[ -z "$repository" ]]; then
  repository="$(gh repo view --json nameWithOwner --jq '.nameWithOwner')"
fi

if ! command -v gh >/dev/null 2>&1; then
  echo "gh CLI is required" >&2
  exit 1
fi

# Context names MUST exactly match the job `name:` fields in .github/workflows/ci.yml,
# otherwise GitHub waits forever for a check that no job ever reports.
payload="$(python3 - <<'PY'
import json

contexts = [
    "unittest (python 3.10)",
    "unittest (python 3.11)",
    "unittest (python 3.12)",
    "unittest (python 3.13)",
    "ruff",
    "mypy",
    "build sdist + wheel",
    "packaging golden path",
]

print(json.dumps({
    "required_status_checks": {
        "strict": True,
        "contexts": contexts,
    },
    "enforce_admins": True,
    # Solo maintainer: GitHub rejects self-review, so a count of 1 would deadlock
    # every agent PR. The gate is the full required-check list instead; human review
    # happens asynchronously after merge (revert-based).
    "required_pull_request_reviews": {
        "dismiss_stale_reviews": True,
        "require_code_owner_reviews": False,
        "required_approving_review_count": 0,
    },
    "restrictions": None,
    "allow_force_pushes": False,
    "allow_deletions": False,
    "required_linear_history": True,
    "allow_auto_merge": False,
    "required_conversation_resolution": True,
}))
PY
)"

gh api \
  --method PUT \
  "repos/$repository/branches/$branch/protection" \
  --input <(printf '%s' "$payload")

echo "Applied branch protection to $repository:$branch"
