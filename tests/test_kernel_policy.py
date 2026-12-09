"""Tests for governance: the two brakes (ceiling + human gate) and their fail-closed edges."""

from __future__ import annotations

import unittest

from subcent_si_ltd.config import GovernanceConfig
from subcent_si_ltd.kernel.envelope import RiskTier
from subcent_si_ltd.kernel.policy import Decision, GovernancePolicy, requires_human


def policy_for(**overrides: object) -> GovernancePolicy:
    return GovernancePolicy(GovernanceConfig(**overrides))  # type: ignore[arg-type]


class DefaultConfigTests(unittest.TestCase):
    def test_nobody_may_act_by_default(self) -> None:
        result = policy_for().evaluate(role="worker", risk_tier=RiskTier.READ_ONLY)
        self.assertIs(result.decision, Decision.DENIED)
        self.assertIn("not allowlisted", result.reason)

    def test_ceiling_defaults_to_read_only(self) -> None:
        self.assertEqual(policy_for().ceiling, RiskTier.READ_ONLY)

    def test_reason_is_always_populated(self) -> None:
        for role in ("worker", "executive", ""):
            for tier in RiskTier:
                with self.subTest(role=role, tier=tier):
                    self.assertTrue(policy_for().evaluate(role=role, risk_tier=tier).reason)


class CeilingTests(unittest.TestCase):
    def test_role_outside_allowlist_denied_even_below_ceiling(self) -> None:
        policy = GovernancePolicy(GovernanceConfig(allowed_roles=("engineer",), max_risk_tier="irreversible"))
        result = policy.evaluate(role="contractor", risk_tier=RiskTier.READ_ONLY)
        self.assertIs(result.decision, Decision.DENIED)

    def test_allowlisted_role_below_ceiling_allowed(self) -> None:
        policy = GovernancePolicy(
            GovernanceConfig(
                allowed_roles=("engineer",),
                max_risk_tier="internal_write",
                human_gate_tiers=("external_effect", "irreversible"),
            )
        )
        result = policy.evaluate(role="engineer", risk_tier=RiskTier.INTERNAL_WRITE)
        self.assertIs(result.decision, Decision.ALLOW)

    def test_declared_tier_above_ceiling_denied(self) -> None:
        policy = GovernancePolicy(GovernanceConfig(allowed_roles=("worker",), max_risk_tier="read_only"))
        result = policy.evaluate(role="worker", risk_tier=RiskTier.EXTERNAL_EFFECT)
        self.assertIs(result.decision, Decision.DENIED)
        self.assertIn("exceeds granted ceiling", result.reason)

    def test_gating_a_tier_does_not_remove_it_from_the_ceiling(self) -> None:
        # Gated work is work a human can approve; if gating also lowered the ceiling, an
        # approval could never permit anything and the quorum logic would be inert.
        policy = GovernancePolicy(
            GovernanceConfig(
                allowed_roles=("worker",),
                max_risk_tier="irreversible",
                human_gate_tiers=("internal_write", "external_effect", "irreversible"),
            )
        )
        self.assertEqual(policy.ceiling, RiskTier.IRREVERSIBLE)
        result = policy.evaluate(
            role="worker",
            risk_tier=RiskTier.IRREVERSIBLE,
            task_id="t1",
            approvals=("alice",),
        )
        self.assertIs(result.decision, Decision.REQUIRE_HUMAN)

    def test_no_gated_tiers_leaves_declared_ceiling_intact(self) -> None:
        policy = GovernancePolicy(
            GovernanceConfig(allowed_roles=("worker",), max_risk_tier="external_effect", human_gate_tiers=())
        )
        self.assertEqual(policy.ceiling, RiskTier.EXTERNAL_EFFECT)
        self.assertIs(
            policy.evaluate(role="worker", risk_tier=RiskTier.EXTERNAL_EFFECT).decision, Decision.ALLOW
        )

    def test_malformed_ceiling_fails_closed(self) -> None:
        # An unrecognised tier declaration resolves to the most dangerous tier, so a typo
        # in configuration can never widen an agent's authority.
        policy = GovernancePolicy(GovernanceConfig(allowed_roles=("worker",), max_risk_tier="everything"))
        self.assertEqual(policy.ceiling, RiskTier.IRREVERSIBLE)

    def test_authority_above_the_ceiling_cannot_be_approved_away(self) -> None:
        policy = GovernancePolicy(
            GovernanceConfig(
                allowed_roles=("worker",),
                max_risk_tier="internal_write",
                principals=(("alice", 5), ("bob", 5)),
                quorum_weight=1,
            )
        )
        result = policy.evaluate(
            role="worker", risk_tier=RiskTier.IRREVERSIBLE, task_id="t1", approvals=("alice", "bob")
        )
        self.assertIs(result.decision, Decision.DENIED)


class HumanGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = GovernanceConfig(
            allowed_roles=("worker",),
            max_risk_tier="irreversible",
            human_gate_tiers=("internal_write", "external_effect", "irreversible"),
            principals=(("alice", 1), ("bob", 1), ("heavy", 3)),
            quorum_weight=2,
        )
        self.policy = GovernancePolicy(self.config)

    def test_ungated_tier_runs_without_approval(self) -> None:
        result = self.policy.evaluate(role="worker", risk_tier=RiskTier.READ_ONLY)
        self.assertIs(result.decision, Decision.ALLOW)

    def test_no_approvals_means_human_required_not_denied(self) -> None:
        result = self.policy.evaluate(role="worker", risk_tier=RiskTier.EXTERNAL_EFFECT)
        self.assertIs(result.decision, Decision.REQUIRE_HUMAN)
        self.assertIn("no registered approval", result.reason)

    def test_below_quorum_still_requires_human(self) -> None:
        result = self.policy.evaluate(
            role="worker", risk_tier=RiskTier.EXTERNAL_EFFECT, task_id="t1", approvals=("alice",)
        )
        self.assertIs(result.decision, Decision.REQUIRE_HUMAN)
        self.assertIn("below quorum", result.reason)

    def test_quorum_satisfied_allows(self) -> None:
        result = self.policy.evaluate(
            role="worker", risk_tier=RiskTier.EXTERNAL_EFFECT, task_id="t1", approvals=("alice", "bob")
        )
        self.assertIs(result.decision, Decision.ALLOW)

    def test_weighted_principal_can_reach_quorum_alone(self) -> None:
        result = self.policy.evaluate(
            role="worker", risk_tier=RiskTier.EXTERNAL_EFFECT, task_id="t1", approvals=("heavy",)
        )
        self.assertIs(result.decision, Decision.ALLOW)

    def test_approval_from_unregistered_principal_never_counts(self) -> None:
        result = self.policy.evaluate(
            role="worker",
            risk_tier=RiskTier.EXTERNAL_EFFECT,
            task_id="t1",
            approvals=("mallory", "alice", "bob"),
        )
        self.assertIs(result.decision, Decision.REQUIRE_HUMAN)
        self.assertIn("not in the registry", result.reason)

    def test_veto_overrides_a_satisfied_quorum(self) -> None:
        result = self.policy.evaluate(
            role="worker",
            risk_tier=RiskTier.EXTERNAL_EFFECT,
            task_id="t1",
            approvals=("alice", "bob"),
            vetoes=("alice",),
        )
        self.assertIs(result.decision, Decision.DENIED)
        self.assertIn("vetoed by alice", result.reason)

    def test_configured_veto_holder_blocks_without_a_recorded_veto(self) -> None:
        # A principal listed in veto_principals blocks the task even without a recorded veto.
        config = GovernanceConfig(
            allowed_roles=("worker",),
            max_risk_tier="irreversible",
            principals=(("alice", 1), ("bob", 1)),
            quorum_weight=2,
            veto_principals=("bob",),
        )
        result = GovernancePolicy(config).evaluate(
            role="worker",
            risk_tier=RiskTier.INTERNAL_WRITE,
            task_id="t1",
            approvals=("alice", "bob"),
            vetoes=("bob",),
        )
        self.assertIs(result.decision, Decision.DENIED)

    def test_veto_from_unregistered_principal_is_ignored(self) -> None:
        result = self.policy.evaluate(
            role="worker",
            risk_tier=RiskTier.EXTERNAL_EFFECT,
            task_id="t1",
            approvals=("alice", "bob"),
            vetoes=("mallory",),
        )
        self.assertIs(result.decision, Decision.ALLOW)

    def test_zero_weight_principal_cannot_approve(self) -> None:
        config = GovernanceConfig(
            allowed_roles=("worker",), max_risk_tier="irreversible", principals=(("ghost", 0), ("alice", 1))
        )
        result = GovernancePolicy(config).evaluate(
            role="worker", risk_tier=RiskTier.INTERNAL_WRITE, task_id="t1", approvals=("ghost",)
        )
        self.assertIs(result.decision, Decision.REQUIRE_HUMAN)

    def test_empty_principal_registry_can_never_satisfy_quorum(self) -> None:
        config = GovernanceConfig(allowed_roles=("worker",), max_risk_tier="irreversible")
        result = GovernancePolicy(config).evaluate(
            role="worker",
            risk_tier=RiskTier.INTERNAL_WRITE,
            task_id="t1",
            approvals=("alice", "bob", "carol"),
        )
        self.assertIs(result.decision, Decision.REQUIRE_HUMAN)


class ReportingHelperTests(unittest.TestCase):
    def test_requires_human_tracks_configuration(self) -> None:
        config = GovernanceConfig(human_gate_tiers=("external_effect",))
        self.assertTrue(requires_human(config, RiskTier.EXTERNAL_EFFECT))
        self.assertFalse(requires_human(config, RiskTier.READ_ONLY))

    def test_gated_tiers_normalises_declarations(self) -> None:
        policy = GovernancePolicy(GovernanceConfig(human_gate_tiers=("External-Effect", "nonsense")))
        self.assertIn(RiskTier.EXTERNAL_EFFECT, policy.gated_tiers)
        # A typo in a gate resolves to the most dangerous tier rather than vanishing.
        self.assertIn(RiskTier.IRREVERSIBLE, policy.gated_tiers)


if __name__ == "__main__":
    unittest.main()
