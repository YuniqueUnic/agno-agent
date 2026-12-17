"""Typed runtime configuration loaded from environment variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from agno_agent.allowlist import parse_allowed_users

DEFAULT_PHOTON_API_URL = "https://api.photon.codes"
# The Photon API date the agent's code reads and writes. Change it only together
# with the code, after reading that date's changelog.
DEFAULT_PHOTON_API_VERSION = "2026-07-01"
DEFAULT_OPENROUTER_MODEL = "openai/gpt-5-mini"
DEFAULT_DATA_DIR = "data"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_HISTORY_RUNS = 8


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


def _required_env(env: Mapping[str, str], name: str, missing: list[str]) -> str:
    value = env.get(name, "").strip()
    if not value:
        missing.append(name)
    return value


def _parse_positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be positive, got {value}")
    return value


@dataclass(frozen=True)
class AppConfig:
    """Immutable application configuration."""

    photon_project_id: str
    photon_api_key: str = field(repr=False)
    photon_api_url: str
    allowed_users: frozenset[str]
    openrouter_api_key: str = field(repr=False)
    model_id: str
    data_dir: Path
    # Bearer token for the AgentOS HTTP API; None when OS_SECURITY_KEY is unset or blank.
    os_security_key: str | None = field(default=None, repr=False)
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    history_runs: int = DEFAULT_HISTORY_RUNS
    enable_user_memories: bool = True
    photon_api_version: str = DEFAULT_PHOTON_API_VERSION

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> AppConfig:
        """Load and validate configuration from the environment."""
        source = os.environ if env is None else env
        missing: list[str] = []

        photon_project_id = _required_env(source, "PHOTON_PROJECT_ID", missing)
        photon_api_key = _required_env(source, "PHOTON_API_KEY", missing)
        openrouter_api_key = _required_env(source, "OPENROUTER_API_KEY", missing)

        if missing:
            names = ", ".join(missing)
            raise ConfigError(f"Missing required environment variable(s): {names}")

        photon_api_url = (
            source.get("PHOTON_API_URL", "").strip().rstrip("/") or DEFAULT_PHOTON_API_URL
        )
        photon_api_version = (
            source.get("PHOTON_API_VERSION", "").strip() or DEFAULT_PHOTON_API_VERSION
        )
        model_id = source.get("AGNO_MODEL", "").strip() or DEFAULT_OPENROUTER_MODEL
        data_dir = Path(source.get("DATA_DIR", "").strip() or DEFAULT_DATA_DIR)
        host = source.get("HOST", "").strip() or DEFAULT_HOST
        port = _parse_positive_int(source, "PORT", DEFAULT_PORT)
        history_runs = _parse_positive_int(source, "AGNO_HISTORY_RUNS", DEFAULT_HISTORY_RUNS)
        os_security_key = source.get("OS_SECURITY_KEY", "").strip() or None

        return cls(
            photon_project_id=photon_project_id,
            photon_api_key=photon_api_key,
            photon_api_url=photon_api_url,
            allowed_users=parse_allowed_users(source.get("PHOTON_ALLOWED_USERS")),
            openrouter_api_key=openrouter_api_key,
            model_id=model_id,
            data_dir=data_dir,
            os_security_key=os_security_key,
            host=host,
            port=port,
            history_runs=history_runs,
            photon_api_version=photon_api_version,
        )

    @property
    def db_path(self) -> Path:
        """Path to the SQLite database storing sessions and user memories."""
        return self.data_dir / "agno.db"

    @property
    def cursor_path(self) -> Path:
        """Path to the persisted Photon event-stream cursor file."""
        return self.data_dir / "photon-cursor.json"
