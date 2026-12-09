"""Environment-backed configuration helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def env_bool(name: str, default: bool = False) -> bool:
    """Read a boolean flag from the environment.

    Accepts ``1/true/yes/on`` and ``0/false/no/off`` (case-insensitive).
    Unknown or unset values fall back to ``default``.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return default


def env_int(name: str, default: int = 0) -> int:
    """Read an integer from the environment; unset or malformed values use ``default``."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def env_str(name: str, default: str = "") -> str:
    """Read a string from the environment; unset values use ``default``."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw


def env_weight_map(name: str) -> dict[str, int]:
    """Parse ``principal:weight,principal:weight`` into a mapping.

    Malformed entries are dropped (they cannot be attributed to a principal), and a
    malformed or non-positive weight falls back to ``1``. Callers treat an empty result
    as "no principals", which must never satisfy a quorum.
    """
    raw = env_str(name)
    parsed: dict[str, int] = {}
    for entry in raw.split(","):
        principal, separator, weight_raw = entry.partition(":")
        principal = principal.strip()
        if not principal or not separator:
            continue
        try:
            weight = int(weight_raw.strip())
        except ValueError:
            weight = 1
        parsed[principal] = weight if weight > 0 else 1
    return parsed


@dataclass(frozen=True)
class ServiceConfig:
    """Fail-closed defaults for internal services.

    Everything is disabled unless explicitly enabled via environment variables, so a
    misconfigured deployment never silently turns on network or privileged behavior.
    """

    service_name: str = "subcent-si-ltd"
    enabled: bool = False
    max_retries: int = 0
    labels: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_env(cls, prefix: str = "SUBCENT_") -> "ServiceConfig":
        """Build the config from ``<PREFIX>*`` environment variables."""
        return cls(
            service_name=env_str(f"{prefix}SERVICE_NAME", cls.service_name),
            enabled=env_bool(f"{prefix}ENABLED", default=False),
            max_retries=max(0, env_int(f"{prefix}MAX_RETRIES", default=0)),
            labels=tuple(part.strip() for part in env_str(f"{prefix}LABELS").split(",") if part.strip()),
        )


@dataclass(frozen=True)
class KernelConfig:
    """Fail-closed defaults for the autonomy kernel (orchestration loop).

    The kernel is disabled unless ``<PREFIX>ENABLED`` is explicitly turned on, and every
    limit defaults to the most restrictive value that still permits one attempt: an
    unset deployment can never produce unbounded retries, budgets, or wall-clock work.
    """

    enabled: bool = False
    max_tasks_per_cycle: int = 1
    max_cycles: int = 1
    default_max_attempts: int = 1
    retry_backoff_base_ms: int = 0
    retry_backoff_cap_ms: int = 0
    budget_tokens_per_cycle: int = 0
    cost_limit_per_cycle: int = 0

    @classmethod
    def from_env(cls, prefix: str = "SUBCENT_KERNEL_") -> "KernelConfig":
        """Build the kernel config from ``<PREFIX>*`` environment variables."""
        return cls(
            enabled=env_bool(f"{prefix}ENABLED", default=False),
            max_tasks_per_cycle=max(1, env_int(f"{prefix}MAX_TASKS_PER_CYCLE", default=1)),
            max_cycles=max(1, env_int(f"{prefix}MAX_CYCLES", default=1)),
            default_max_attempts=max(1, env_int(f"{prefix}DEFAULT_MAX_ATTEMPTS", default=1)),
            retry_backoff_base_ms=max(0, env_int(f"{prefix}RETRY_BACKOFF_BASE_MS", default=0)),
            retry_backoff_cap_ms=max(0, env_int(f"{prefix}RETRY_BACKOFF_CAP_MS", default=0)),
            budget_tokens_per_cycle=max(0, env_int(f"{prefix}BUDGET_TOKENS_PER_CYCLE", default=0)),
            cost_limit_per_cycle=max(0, env_int(f"{prefix}COST_LIMIT_PER_CYCLE", default=0)),
        )


@dataclass(frozen=True)
class GovernanceConfig:
    """Human-sovereignty settings; the safe direction is always "ask a human".

    ``allowed_roles`` is an explicit allowlist — an empty string means *no* role may act,
    not "all roles". ``human_gate_tiers`` likewise defaults to gating every non-read-only
    tier, and quorum thresholds can only ever be satisfied by principals that appear in
    ``principals`` with a positive weight.
    """

    allowed_roles: tuple[str, ...] = ()
    max_risk_tier: str = "read_only"
    human_gate_tiers: tuple[str, ...] = ("internal_write", "external_effect", "irreversible")
    principals: tuple[tuple[str, int], ...] = ()
    quorum_weight: int = 0
    veto_principals: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, prefix: str = "SUBCENT_GOV_") -> "GovernanceConfig":
        """Build the governance config from ``<PREFIX>*`` environment variables."""
        roles = tuple(part.strip() for part in env_str(f"{prefix}ALLOWED_ROLES").split(",") if part.strip())
        gates = tuple(
            part.strip().lower()
            for part in env_str(
                f"{prefix}HUMAN_GATE_TIERS",
                default="internal_write,external_effect,irreversible",
            ).split(",")
            if part.strip()
        )
        weights = env_weight_map(f"{prefix}PRINCIPALS")
        vetoes = tuple(
            part.strip() for part in env_str(f"{prefix}VETO_PRINCIPALS").split(",") if part.strip()
        )
        return cls(
            allowed_roles=roles,
            max_risk_tier=env_str(f"{prefix}MAX_RISK_TIER", default="read_only").strip().lower()
            or "read_only",
            human_gate_tiers=gates,
            principals=tuple(sorted(weights.items())),
            quorum_weight=max(0, env_int(f"{prefix}QUORUM_WEIGHT", default=0)),
            veto_principals=vetoes,
        )
