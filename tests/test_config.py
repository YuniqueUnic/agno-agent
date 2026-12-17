"""Unit tests for AppConfig environment parsing."""

from __future__ import annotations

from pathlib import Path

import pytest

from agno_agent.config import AppConfig, ConfigError


def _base_env() -> dict[str, str]:
    return {
        "PHOTON_PROJECT_ID": "pho_prj_test123",
        "PHOTON_API_KEY": "pho_sk_test123",
        "OPENROUTER_API_KEY": "sk-or-v1-test123",
    }


def test_from_env_uses_defaults() -> None:
    cfg = AppConfig.from_env(_base_env())
    assert cfg.photon_project_id == "pho_prj_test123"
    assert cfg.photon_api_key == "pho_sk_test123"
    assert cfg.photon_api_url == "https://api.photon.codes"
    assert cfg.photon_api_version == "2026-07-01"
    assert cfg.openrouter_api_key == "sk-or-v1-test123"
    assert cfg.model_id == "openai/gpt-5-mini"
    assert cfg.allowed_users == frozenset()
    assert cfg.data_dir == Path("data")
    assert cfg.db_path == Path("data/agno.db")
    assert cfg.cursor_path == Path("data/photon-cursor.json")
    assert cfg.host == "127.0.0.1"
    assert cfg.os_security_key is None
    assert cfg.port == 8000
    assert cfg.history_runs == 8
    assert cfg.enable_user_memories is True


def test_from_env_parses_overrides_and_allowlist() -> None:
    env = {
        **_base_env(),
        "PHOTON_API_URL": "https://api.staging.photon.codes/",
        "PHOTON_API_VERSION": " 2026-12-01 ",
        "PHOTON_ALLOWED_USERS": " +1 (555) 123-4567 , Alice@Example.COM , ",
        "AGNO_MODEL": "anthropic/claude-sonnet-4",
        "DATA_DIR": "/data",
        "HOST": "127.0.0.1",
        "PORT": "9090",
        "AGNO_HISTORY_RUNS": "12",
        "OS_SECURITY_KEY": " key-from-env ",
    }
    cfg = AppConfig.from_env(env)
    assert cfg.photon_api_url == "https://api.staging.photon.codes"
    assert cfg.photon_api_version == "2026-12-01"
    assert cfg.allowed_users == frozenset({"+15551234567", "alice@example.com"})
    assert cfg.model_id == "anthropic/claude-sonnet-4"
    assert cfg.data_dir == Path("/data")
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 9090
    assert cfg.history_runs == 12
    assert cfg.os_security_key == "key-from-env"
    assert "key-from-env" not in repr(cfg)


@pytest.mark.parametrize("raw_key", ["", "   "])
def test_from_env_treats_blank_security_key_as_unset(raw_key: str) -> None:
    cfg = AppConfig.from_env({**_base_env(), "OS_SECURITY_KEY": raw_key})
    assert cfg.os_security_key is None


def test_from_env_reports_all_missing_required_vars() -> None:
    with pytest.raises(ConfigError) as exc_info:
        AppConfig.from_env({"PHOTON_PROJECT_ID": "pho_prj_only"})
    message = str(exc_info.value)
    assert "PHOTON_API_KEY" in message
    assert "OPENROUTER_API_KEY" in message
    assert "pho_prj_only" not in message


@pytest.mark.parametrize("raw_port", ["abc", "0", "-1"])
def test_from_env_rejects_invalid_port(raw_port: str) -> None:
    env = {**_base_env(), "PORT": raw_port}
    with pytest.raises(ConfigError, match="PORT"):
        AppConfig.from_env(env)


def test_from_env_rejects_non_positive_history_runs() -> None:
    env = {**_base_env(), "AGNO_HISTORY_RUNS": "0"}
    with pytest.raises(ConfigError, match="AGNO_HISTORY_RUNS"):
        AppConfig.from_env(env)
