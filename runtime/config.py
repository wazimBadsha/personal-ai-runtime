"""Configuration loader for the loopback personal-ai-runtime daemon."""

from __future__ import annotations

import hashlib
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .edge import EdgeConfig, LoopbackEdge


@dataclass(frozen=True)
class DaemonConfig:
    bind_host: str
    bind_port: int
    rate_limit_per_minute: int
    bearer_token_env: str
    edge: EdgeConfig


def load_daemon_config(
    config_path: str | Path,
    *,
    env: Mapping[str, str] | None = None,
) -> DaemonConfig:
    """Load edge.toml and fail closed on non-loopback binds, public exposure, or missing token."""
    raw = tomllib.loads(Path(config_path).read_text(encoding="utf-8"))
    bind_host = str(raw.get("bind_host", "127.0.0.1"))
    bind_port = int(raw.get("bind_port", 8000))
    rate_limit = int(raw.get("rate_limit_per_minute", 60))
    token_env = str(raw.get("bearer_token_env", "PERSONAL_AI_RUNTIME_EDGE_TOKEN"))

    public_exposure = raw.get("public_exposure", {})
    if isinstance(public_exposure, Mapping) and bool(public_exposure.get("enabled", False)):
        raise ValueError("public_exposure.enabled must remain false at the local runtime boundary")

    if not LoopbackEdge._is_loopback(bind_host):
        raise ValueError("bind_host must be loopback")
    if bind_port < 0 or bind_port > 65535:
        raise ValueError("bind_port must be between 0 and 65535")
    if rate_limit < 1:
        raise ValueError("rate_limit_per_minute must be positive")

    environ = os.environ if env is None else env
    token = environ.get(token_env, "")
    if not token:
        raise ValueError(f"missing required bearer token in environment variable '{token_env}'")

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    edge = EdgeConfig(
        bind_host=bind_host,
        bearer_token_sha256=token_hash,
        rate_limit_per_minute=rate_limit,
    )
    return DaemonConfig(
        bind_host=bind_host,
        bind_port=bind_port,
        rate_limit_per_minute=rate_limit,
        bearer_token_env=token_env,
        edge=edge,
    )
