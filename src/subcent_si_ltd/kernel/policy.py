"""Governance: the only place that decides whether a task may run.

Two independent brakes are applied, in this order, and both must agree:

1. **Ceiling** — the task's declared risk tier must fit inside the granted ceiling, and
   the acting role must be explicitly allowlisted. An empty allowlist means *nobody*
   may act (it never means "everyone").
2. **Human gate** — tiers listed in ``human_gate_tiers`` additionally require a human
   approval bound to the current ``definition_hash``, satisfying quorum weight, with no
   veto on record.

Anything ambiguous resolves to ``DENIED`` with a reason string that is written into the
audit log, so a refusal is always explainable after the fact.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from ..config import GovernanceConfig
from .envelope import RiskTier


class Decision(enum.Enum):
    """Verdict of a policy evaluation."""

    ALLOW = "allow"
    REQUIRE_HUMAN = "require_human"
    DENIED = "denied"


@dataclass(frozen=True)
class PolicyDecision:
    """Policy verdict plus the human-readable reason (always populated)."""

    decision: Decision
    reason: str

    @property
    def allowed(self) -> bool:
        return self.decision is Decision.ALLOW


def _ceiling(config: GovernanceConfig) -> RiskTier:
    """The granted authority, clamped by a fail-closed parse of ``max_risk_tier``.

    Gating a tier does *not* remove it from the ceiling: a gated tier is work that may run
    once a human has approved it, which is the whole purpose of the quorum below. Walking
    the ceiling down over gated tiers would make every approval inert — gated work would
    be ``DENIED`` (escalated) instead of ``REQUIRE_HUMAN`` (parked until someone signs).
    Authority above the ceiling stays denied outright, with or without approvals.
    """
    return RiskTier.from_declaration(config.max_risk_tier)


class GovernancePolicy:
    """Evaluate a task against the granted authority."""

    def __init__(self, config: GovernanceConfig) -> None:
        self._config = config
        self._ceiling = _ceiling(config)
        self._weights: dict[str, int] = {p: w for p, w in config.principals if w > 0}

    @property
    def ceiling(self) -> RiskTier:
        return self._ceiling

    @property
    def gated_tiers(self) -> frozenset[RiskTier]:
        return frozenset(RiskTier.from_declaration(t) for t in self._config.human_gate_tiers)

    def evaluate(
        self,
        *,
        role: str,
        risk_tier: RiskTier,
        task_id: str = "",
        definition_hash: str = "",
        approvals: tuple[str, ...] = (),
        vetoes: tuple[str, ...] = (),
    ) -> PolicyDecision:
        """Decide whether ``role`` may execute a task of ``risk_tier``.

        ``approvals``/``vetoes`` must already be filtered to the task's current
        ``definition_hash`` by the caller — an approval for a stale contract is not an
        approval at all.
        """
        clean_role = role.strip()
        if clean_role not in self._config.allowed_roles:
            return PolicyDecision(Decision.DENIED, f"role {clean_role!r} is not allowlisted")

        if risk_tier > self._ceiling:
            return PolicyDecision(
                Decision.DENIED,
                f"risk tier {risk_tier.name} exceeds granted ceiling {self._ceiling.name}",
            )

        if risk_tier not in self.gated_tiers:
            return PolicyDecision(Decision.ALLOW, f"{risk_tier.name} is below the human gate")

        # From here on a human must have said yes. Absent data means "no".
        subject = task_id or definition_hash[:12] or "task"
        known = tuple(p for p in approvals if p in self._weights)
        unknown = tuple(sorted(set(approvals) - set(self._weights)))
        if unknown:
            return PolicyDecision(
                Decision.REQUIRE_HUMAN,
                f"{subject}: approval from principal(s) not in the registry: {', '.join(unknown)}",
            )
        if not known:
            return PolicyDecision(
                Decision.REQUIRE_HUMAN,
                f"{subject} is tier {risk_tier.name} and carries no registered approval",
            )

        vetoed = tuple(p for p in vetoes if p in self._weights)
        configured_veto = tuple(sorted(set(self._config.veto_principals) & set(vetoes)))
        if vetoed or configured_veto:
            who = ", ".join(sorted({*vetoed, *configured_veto}))
            return PolicyDecision(Decision.DENIED, f"{subject} vetoed by {who}")

        weight = sum(self._weights[p] for p in known)
        if weight < self._config.quorum_weight:
            return PolicyDecision(
                Decision.REQUIRE_HUMAN,
                f"{subject}: approval weight {weight} below quorum {self._config.quorum_weight}",
            )
        return PolicyDecision(Decision.ALLOW, f"{subject}: quorum satisfied (weight {weight})")


def requires_human(config: GovernanceConfig, risk_tier: RiskTier) -> bool:
    """Whether a tier needs human sign-off under ``config`` (used for reporting)."""
    return risk_tier in frozenset(RiskTier.from_declaration(t) for t in config.human_gate_tiers)
