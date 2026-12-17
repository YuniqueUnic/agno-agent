"""Integration tests for AgentOS assembly, health route, and resource lifecycle."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from agno.agent import Agent
from fastapi.testclient import TestClient

from agno_agent.allowlist import AllowlistGuard, FilteredResponder
from agno_agent.app import GuardedPhotonInterface, create_agent_os
from agno_agent.config import AppConfig


def _make_config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        photon_project_id="pho_prj_test123",
        photon_api_key="pho_sk_test123",
        photon_api_url="https://api.photon.codes",
        allowed_users=frozenset({"+15551234567"}),
        openrouter_api_key="sk-or-v1-test123",
        model_id="openai/gpt-5-mini",
        data_dir=tmp_path / "state",
    )


async def test_create_agent_os_wires_agent_interface_and_health_route(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    agent_os = create_agent_os(cfg, allowlist_guard=AllowlistGuard(cfg.allowed_users))

    assert cfg.data_dir.is_dir()
    assert agent_os.telemetry is False
    assert agent_os.agents is not None and len(agent_os.agents) == 1

    agent = agent_os.agents[0]
    assert isinstance(agent, Agent)
    assert agent.id == "agno-agent"
    assert agent.telemetry is False
    assert agent.markdown is False
    assert agent.add_history_to_context is True
    assert agent.update_memory_on_run is True
    assert agent.add_memories_to_context is True
    assert agent.send_media_to_model is True

    assert agent_os.interfaces is not None and len(agent_os.interfaces) == 1
    interface = agent_os.interfaces[0]
    assert isinstance(interface, GuardedPhotonInterface)
    assert isinstance(interface.responder, FilteredResponder)

    app = agent_os.get_app()
    # Call /health without entering lifespan so no live Socket.IO connection is attempted.
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200

    await interface.aclose()


async def test_agent_os_api_requires_the_security_key(tmp_path: Path) -> None:
    unset = create_agent_os(_make_config(tmp_path), allowlist_guard=AllowlistGuard(frozenset()))
    configured = create_agent_os(
        replace(_make_config(tmp_path), os_security_key="test-key"),
        allowlist_guard=AllowlistGuard(frozenset()),
    )
    unset_client = TestClient(unset.get_app())
    client = TestClient(configured.get_app())

    assert unset_client.get("/health").status_code == 200
    assert unset_client.get("/openapi.json").status_code == 404
    assert unset_client.get("/agents").status_code == 401
    assert client.get("/agents").status_code == 401
    assert client.get("/agents", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/agents", headers={"Authorization": "Bearer test-key"}).status_code == 200

    for agent_os in (unset, configured):
        assert agent_os.interfaces is not None
        await agent_os.interfaces[0].aclose()
