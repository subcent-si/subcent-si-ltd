"""Tests for repository-level AI-agent guardrail configuration."""

from __future__ import annotations

import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class TestRepositoryGuardrails(unittest.TestCase):
    def test_pr_template_requires_review_and_test_evidence(self) -> None:
        template = (ROOT / ".github" / "pull_request_template.md").read_text(encoding="utf-8")

        self.assertIn("## Purpose", template)
        self.assertIn("python -m unittest discover -s tests -v", template)
        self.assertIn("## Breaking Changes", template)
        self.assertIn("## Security and Supply Chain", template)
        self.assertIn("## Rollback", template)

    def test_branch_protection_covers_required_ci_checks(self) -> None:
        script = (ROOT / ".github" / "scripts" / "apply_branch_protection.sh").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

        for check in (
            "unittest (python 3.10)",
            "ruff",
            "mypy",
            "build sdist + wheel",
            "packaging golden path",
        ):
            self.assertIn(check, script)
        # Every required context must actually be produced by a CI job name.
        self.assertIn("name: unittest (python ${{ matrix.python-version }})", workflow)
        self.assertIn("name: ruff", workflow)
        self.assertIn("name: mypy", workflow)
        self.assertIn("name: build sdist + wheel", workflow)
        self.assertIn("name: packaging golden path", workflow)
        self.assertIn('allow_force_pushes": False', script)
        self.assertIn('allow_deletions": False', script)
        self.assertIn('enforce_admins": True', script)
        # Solo maintainer: GitHub rejects self-review, so the merge gate is the full
        # required-check list (count 0), not human approval. See script comments.
        self.assertIn('required_approving_review_count": 0', script)

    def test_issue_templates_require_acceptance_and_regression(self) -> None:
        feature = (ROOT / ".github" / "ISSUE_TEMPLATE" / "feature.yml").read_text(encoding="utf-8")
        bug = (ROOT / ".github" / "ISSUE_TEMPLATE" / "bug.yml").read_text(encoding="utf-8")

        self.assertIn("Acceptance criteria", feature)
        self.assertIn("Required tests", feature)
        self.assertIn("preserves fail-closed behavior", feature)
        self.assertIn("Reproduction", bug)
        self.assertIn("A focused regression test", bug)

    def test_agent_operations_documents_fail_closed_workflow(self) -> None:
        instructions = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

        self.assertIn("never commit or push to `main` directly", instructions)
        self.assertIn("never merge with a red", instructions)
        self.assertIn("python -m unittest discover -s tests -v", instructions)
        self.assertIn("Runtime dependency changes", instructions)
        self.assertIn("Fail-closed stopping rules", instructions)

    def test_skills_exist_and_are_discoverable(self) -> None:
        skills_dir = ROOT / ".github" / "skills"
        skill_files = sorted(p.parent.name for p in skills_dir.glob("*/SKILL.md"))
        self.assertEqual(skill_files, ["adding-a-service", "reviewing-prs"])

        instructions = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        for name in skill_files:
            skill = (skills_dir / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn(f"name: {name}", skill)
            self.assertIn("description:", skill)
            self.assertIn(name, instructions)


if __name__ == "__main__":
    unittest.main()
