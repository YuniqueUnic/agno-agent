"""Sender allowlist enforcement matching Photon template conventions."""

from __future__ import annotations

import importlib
import logging
import re
from collections import OrderedDict
from collections.abc import Mapping
from enum import Enum, auto
from typing import Any, Protocol

from agno_photon.delivery import Disposition
from agno_photon.events import PhotonEvent
from photon_api import ApiError, TransportError

logger = logging.getLogger(__name__)

_PHONE_LIKE_RE = re.compile(r"^[\d\s().+-]+$")
_NON_PHONE_CHARS_RE = re.compile(r"[^\d+]")
_MAX_CACHE_SIZE = 1024


class AllowDecision(Enum):
    """Explicit outcome of checking an inbound sender against the allowlist."""

    ALLOW = auto()
    DENY = auto()
    RETRY = auto()


def normalize_handle(handle: str) -> str:
    """Normalize phone numbers to E.164-like digits/+ and other handles to lowercase."""
    value = handle.strip().lower()
    if not value:
        return ""
    if _PHONE_LIKE_RE.match(value):
        return _NON_PHONE_CHARS_RE.sub("", value)
    return value


def parse_allowed_users(raw: str | None) -> frozenset[str]:
    """Parse a comma-separated PHOTON_ALLOWED_USERS value into normalized handles."""
    if not raw:
        return frozenset()
    normalized = (normalize_handle(part) for part in raw.split(","))
    return frozenset(item for item in normalized if item)


class HandleLookup(Protocol):
    """Resolve a Photon sender user ID to its normalized platform handle."""

    async def lookup_handle(self, sender_id: str) -> str | None: ...

    async def aclose(self) -> None: ...


class PhotonHandleLookup:
    """Resolve and cache sender handles through the public Photon Python SDK.

    The SDK client comes from the photonhq-api entry point for ``api_version``, so every lookup
    sends the same Photon API date as the rest of the agent.
    """

    def __init__(
        self,
        *,
        project_id: str,
        api_key: str,
        base_url: str,
        api_version: str,
        cache_size: int = _MAX_CACHE_SIZE,
    ) -> None:
        entry = importlib.import_module(f"photon_api.v{api_version.replace('-', '_')}")
        self._project_id = project_id
        self._cache_size = cache_size
        self._cache: OrderedDict[str, str | None] = OrderedDict()
        self._rpc: Any = importlib.import_module(f"{entry.__name__}.rpc_generated")
        self._sdk: Any = entry.AsyncPhoton(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    async def lookup_handle(self, sender_id: str) -> str | None:
        if sender_id in self._cache:
            self._cache.move_to_end(sender_id)
            return self._cache[sender_id]

        path = self._rpc.GetUserPath(id=self._project_id, userId=sender_id)
        user = await self._sdk.projects.get_user(self._rpc.GetUserInput(path=path))
        handle = _extract_handle(user)
        self._remember(sender_id, handle)
        return handle

    def _remember(self, sender_id: str, handle: str | None) -> None:
        self._cache[sender_id] = handle
        self._cache.move_to_end(sender_id)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)

    async def aclose(self) -> None:
        await self._sdk.close()


def _extract_handle(user: object) -> str | None:
    if user is None:
        return None
    inner = getattr(user, "root", user)
    nested = getattr(inner, "root", inner)
    handle = getattr(nested, "handle", None)
    if isinstance(handle, str) and handle.strip():
        return normalize_handle(handle)
    return None


class AllowlistGuard:
    """Decide whether an inbound Photon sender is permitted to invoke the agent."""

    def __init__(
        self,
        allowed_users: frozenset[str],
        lookup: HandleLookup | None = None,
    ) -> None:
        self._allowed = allowed_users
        self._lookup = lookup

    @property
    def enabled(self) -> bool:
        return bool(self._allowed)

    async def check(self, sender_id: str, handle: str | None = None) -> AllowDecision:
        """Decide on a sender; ``handle`` is the event's own sender handle, when it carries one.

        The handle on the event is the sender's User snapshot, so it decides without a lookup.
        """
        if not self._allowed:
            return AllowDecision.ALLOW
        if normalize_handle(sender_id) in self._allowed:
            return AllowDecision.ALLOW
        if handle is not None and handle.strip():
            if normalize_handle(handle) in self._allowed:
                return AllowDecision.ALLOW
            return AllowDecision.DENY
        if self._lookup is None:
            return AllowDecision.DENY

        try:
            handle = await self._lookup.lookup_handle(sender_id)
        except TransportError as exc:
            logger.warning("Temporary error resolving sender %s: %s", sender_id, exc)
            return AllowDecision.RETRY
        except ApiError as exc:
            status = exc.status
            if status in {408, 429} or status >= 500:
                logger.warning("Retryable Photon API error (%s) for sender %s", status, sender_id)
                return AllowDecision.RETRY
            logger.warning("Non-retryable Photon API error (%s) for sender %s", status, sender_id)
            return AllowDecision.DENY

        if handle is not None and handle in self._allowed:
            return AllowDecision.ALLOW
        return AllowDecision.DENY

    async def aclose(self) -> None:
        if self._lookup is not None:
            await self._lookup.aclose()


class BatchResponder(Protocol):
    """Subset of PhotonResponder used by PhotonInterface."""

    async def handle(self, event: PhotonEvent) -> Disposition: ...

    async def handle_batch(self, events: list[PhotonEvent]) -> Mapping[str, Disposition]: ...


def _sender_snapshot(event: PhotonEvent) -> Mapping[str, object]:
    """The ``sentBy`` User snapshot of a ``message.*`` event, or an empty mapping."""
    data = event.raw.get("data")
    obj = data.get("object") if isinstance(data, Mapping) else None
    sent_by = obj.get("sentBy") if isinstance(obj, Mapping) else None
    return sent_by if isinstance(sent_by, Mapping) else {}


class FilteredResponder:
    """Wrap a PhotonResponder so only allowed people reach the agent.

    Only ``message.received`` events sent by a human are answered. Other message events
    (outbound, status, edits) and messages from other agents are skipped before any
    allowlist lookup, which also keeps two agents from answering each other in a loop.
    """

    def __init__(self, inner: BatchResponder, guard: AllowlistGuard) -> None:
        self._inner = inner
        self._guard = guard

    async def _screen(self, event: PhotonEvent) -> Disposition | None:
        """Return the final disposition for a filtered event, or None to pass it on."""
        if event.message is None:
            return None
        sender = _sender_snapshot(event)
        if event.type != "message.received" or sender.get("kind") != "human":
            return Disposition.SKIPPED
        handle = sender.get("handle")
        decision = await self._guard.check(
            event.message.sender_id, handle if isinstance(handle, str) else None
        )
        if decision is AllowDecision.DENY:
            return Disposition.SKIPPED
        if decision is AllowDecision.RETRY:
            return Disposition.RETRY
        return None

    async def handle(self, event: PhotonEvent) -> Disposition:
        screened = await self._screen(event)
        if screened is not None:
            return screened
        return await self._inner.handle(event)

    async def handle_batch(self, events: list[PhotonEvent]) -> dict[str, Disposition]:
        dispositions: dict[str, Disposition] = {}
        passed: list[PhotonEvent] = []
        for event in events:
            screened = await self._screen(event)
            if screened is None:
                passed.append(event)
            else:
                dispositions[event.id] = screened

        if passed:
            dispositions.update(await self._inner.handle_batch(passed))
        return dispositions
