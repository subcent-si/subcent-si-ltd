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
