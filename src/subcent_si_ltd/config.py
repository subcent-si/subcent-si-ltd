"""Environment-backed configuration helpers."""

from __future__ import annotations

import os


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
