"""Wire Agno AgentOS, Photon event stream, allowlist, memory, and tools."""

from __future__ import annotations

import logging
import secrets
from typing import Any

from agno.agent import Agent
from agno.db.sqlite import SqliteDb
from agno.models.openrouter import OpenRouter
from agno.os import AgentOS
from agno.os.settings import AgnoAPISettings
from agno_photon import PhotonClient, PhotonTools
from agno_photon.agentos import EventStreamTransport, PhotonInterface

from agno_agent.allowlist import AllowlistGuard, FilteredResponder, PhotonHandleLookup
from agno_agent.config import AppConfig
from agno_agent.cursor import FileCursorStore
from agno_agent.instructions import AGENT_NAME, INSTRUCTIONS
from agno_agent.tools import fetch_webpage, get_current_time

_SCOPED_PHOTON_TOOLS = ["send_message", "list_messages"]

logger = logging.getLogger(__name__)


def _api_security_key(config: AppConfig) -> str:
    """Return the AgentOS bearer key, generating one when none is configured.

    The AgentOS HTTP API runs the agent with full project reach, outside the per-conversation
    confinement and the sender allowlist, so it must never run without authentication.
    """
    if config.os_security_key is not None:
        return config.os_security_key
    logger.warning(
        "OS_SECURITY_KEY is not set; the AgentOS API uses a random key for this process. "
        "Set OS_SECURITY_KEY (e.g. `openssl rand -hex 32`) to call the API yourself."
    )
    return secrets.token_hex(32)


class GuardedPhotonInterface(PhotonInterface):
    """PhotonInterface with sender allowlist enforcement and explicit resource cleanup."""

    def __init__(
        self,
        *args: Any,
        allowlist: AllowlistGuard,
        close_client: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._allowlist = allowlist
        self._close_client = close_client
        self.responder = FilteredResponder(self.responder, allowlist)  # type: ignore[assignment]

    async def aclose(self) -> None:
        try:
            await super().aclose()
        finally:
            try:
                await self._allowlist.aclose()
            finally:
                if self._close_client:
                    try:
                        await self.client.aclose()
                    finally:
                        self.client.close()


def create_agent_os(
    config: AppConfig,
    *,
    allowlist_guard: AllowlistGuard | None = None,
) -> AgentOS:
    """Build the AgentOS instance configured for Photon event-stream delivery."""
    config.data_dir.mkdir(parents=True, exist_ok=True)

    client = PhotonClient(
        project_id=config.photon_project_id,
        auth=config.photon_api_key,
        base_url=config.photon_api_url,
        api_version=config.photon_api_version,
    )
    db = SqliteDb(id="agno-agent-db", db_file=str(config.db_path))
    model = OpenRouter(id=config.model_id, api_key=config.openrouter_api_key)

    agent = Agent(
        id="agno-agent",
        name=AGENT_NAME,
        model=model,
        db=db,
        instructions=INSTRUCTIONS,
        tools=[
            get_current_time,
            fetch_webpage,
            PhotonTools(client, include_tools=_SCOPED_PHOTON_TOOLS),
        ],
        add_history_to_context=True,
        num_history_runs=config.history_runs,
        update_memory_on_run=config.enable_user_memories,
        add_memories_to_context=config.enable_user_memories,
        send_media_to_model=True,
        markdown=False,
        telemetry=False,
    )

    guard = allowlist_guard
    if guard is None:
        lookup = (
            PhotonHandleLookup(
                project_id=config.photon_project_id,
                api_key=config.photon_api_key,
                base_url=config.photon_api_url,
                api_version=config.photon_api_version,
            )
            if config.allowed_users
            else None
        )
        guard = AllowlistGuard(config.allowed_users, lookup=lookup)

    cursor_store = FileCursorStore(config.cursor_path)
    interface = GuardedPhotonInterface(
        agent=agent,
        client=client,
        transport=EventStreamTransport(cursor_store=cursor_store),
        typing_indicator=True,
        read_receipts=True,
        reach="conversation",
        allowlist=guard,
        close_client=True,
    )

    return AgentOS(
        id="agno-agent-os",
        name=AGENT_NAME,
        description="Personal AI assistant connected to messaging channels through Photon.",
        agents=[agent],
        interfaces=[interface],
        # Docs and the OpenAPI schema stay off: they are served without the key.
        settings=AgnoAPISettings(os_security_key=_api_security_key(config), docs_enabled=False),
        telemetry=False,
    )
