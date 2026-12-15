"""Unit tests for sender allowlist normalization, caching, and batch filtering."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace

import pytest
from agno_photon.delivery import Disposition
from agno_photon.events import PhotonEvent, PhotonMessage
from photon_api import ApiError, TransportError
from photon_api.v2026_07_01.rpc_generated import GetUserInput

from agno_agent.allowlist import (
    AllowDecision,
    AllowlistGuard,
    FilteredResponder,
    PhotonHandleLookup,
    normalize_handle,
    parse_allowed_users,
)


class _StubLookup:
    def __init__(self, responses: dict[str, str | None | Exception]) -> None:
        self._responses = responses
        self.calls: list[str] = []
        self.closed = False

    async def lookup_handle(self, sender_id: str) -> str | None:
        self.calls.append(sender_id)
        outcome = self._responses.get(sender_id)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        self.closed = True


class _StubResponder:
    def __init__(self) -> None:
        self.single_events: list[str] = []
        self.batch_events: list[str] = []

    async def handle(self, event: PhotonEvent) -> Disposition:
        self.single_events.append(event.id)
        return Disposition.HANDLED

    async def handle_batch(self, events: list[PhotonEvent]) -> Mapping[str, Disposition]:
        self.batch_events.extend(event.id for event in events)
        return {event.id: Disposition.HANDLED for event in events}


def _message_event(
    event_id: str,
    sender_id: str,
    *,
    event_type: str = "message.received",
    kind: str = "human",
    handle: str | None = None,
) -> PhotonEvent:
    sent_by: dict[str, str] = {"id": sender_id, "kind": kind}
    if handle is not None:
        sent_by["handle"] = handle
    return PhotonEvent(
        id=event_id,
        type=event_type,
        raw={"id": event_id, "type": event_type, "data": {"object": {"sentBy": sent_by}}},
        message=PhotonMessage(
            id=f"msg_{event_id}",
            platform="imessage",
            space_id="pho_spc_1",
            sender_id=sender_id,
            content={"type": "text", "text": "hello"},
        ),
    )


def test_normalize_handle_phones_and_other_identifiers() -> None:
    assert normalize_handle("+1 (555) 123-4567") == "+15551234567"
    assert normalize_handle("  Alice@Example.COM ") == "alice@example.com"
    assert normalize_handle("   ") == ""
    assert parse_allowed_users("+1 (555) 123-4567, Alice@Example.COM,") == frozenset(
        {"+15551234567", "alice@example.com"}
    )


async def test_guard_allows_everyone_when_empty() -> None:
    lookup = _StubLookup({})
    guard = AllowlistGuard(frozenset(), lookup=lookup)
    assert await guard.check("pho_usr_any") is AllowDecision.ALLOW
    assert lookup.calls == []


async def test_guard_checks_direct_id_and_resolved_handle() -> None:
    lookup = _StubLookup(
        {
            "pho_usr_allowed": "+15551234567",
            "pho_usr_stranger": "+19998887777",
            "pho_usr_missing": None,
        }
    )
    guard = AllowlistGuard(frozenset({"+15551234567", "pho_usr_direct"}), lookup=lookup)

    assert await guard.check("pho_usr_direct") is AllowDecision.ALLOW
    assert lookup.calls == []
    assert await guard.check("pho_usr_allowed") is AllowDecision.ALLOW
    assert await guard.check("pho_usr_stranger") is AllowDecision.DENY
    assert await guard.check("pho_usr_missing") is AllowDecision.DENY


def _api_error(status: int, message: str) -> ApiError:
    return ApiError(
        message,
        status=status,
        headers={},
        body=None,
        raw_body="",
        operation_id="getUser",
        request_id=None,
    )


async def test_guard_retries_transient_errors_and_denies_client_errors() -> None:
    lookup = _StubLookup(
        {
            "pho_usr_net": TransportError("connection reset"),
            "pho_usr_503": _api_error(503, "unavailable"),
            "pho_usr_429": _api_error(429, "rate limited"),
            "pho_usr_404": _api_error(404, "not found"),
        }
    )
    guard = AllowlistGuard(frozenset({"+15551234567"}), lookup=lookup)

    assert await guard.check("pho_usr_net") is AllowDecision.RETRY
    assert await guard.check("pho_usr_503") is AllowDecision.RETRY
    assert await guard.check("pho_usr_429") is AllowDecision.RETRY
    assert await guard.check("pho_usr_404") is AllowDecision.DENY


async def test_filtered_responder_routes_batch_by_decision() -> None:
    lookup = _StubLookup(
        {
            "pho_usr_ok": "+15551234567",
            "pho_usr_no": "+10000000000",
            "pho_usr_err": TransportError("timeout"),
        }
    )
    guard = AllowlistGuard(frozenset({"+15551234567"}), lookup=lookup)
    inner = _StubResponder()
    responder = FilteredResponder(inner, guard)

    events = [
        _message_event("evt_ok", "pho_usr_ok"),
        _message_event("evt_no", "pho_usr_no"),
        _message_event("evt_err", "pho_usr_err"),
        PhotonEvent(id="evt_other", type="space.updated", message=None),
    ]
    result = await responder.handle_batch(events)

    assert result == {
        "evt_ok": Disposition.HANDLED,
        "evt_no": Disposition.SKIPPED,
        "evt_err": Disposition.RETRY,
        "evt_other": Disposition.HANDLED,
    }
    assert inner.batch_events == ["evt_ok", "evt_other"]


async def test_filtered_responder_answers_only_human_received_messages() -> None:
    lookup = _StubLookup({})
    inner = _StubResponder()
    responder = FilteredResponder(inner, AllowlistGuard(frozenset(), lookup=lookup))

    events = [
        _message_event("evt_human", "pho_usr_human"),
        _message_event("evt_agent", "pho_usr_bot", kind="agent"),
        _message_event("evt_sent", "pho_usr_line", event_type="message.sent"),
        _message_event("evt_no_sender", "pho_usr_x").model_copy(update={"raw": {}}),
    ]
    result = await responder.handle_batch(events)

    assert result == {
        "evt_human": Disposition.HANDLED,
        "evt_agent": Disposition.SKIPPED,
        "evt_sent": Disposition.SKIPPED,
        "evt_no_sender": Disposition.SKIPPED,
    }
    assert inner.batch_events == ["evt_human"]
    assert await responder.handle(events[1]) is Disposition.SKIPPED
    assert inner.single_events == []


async def test_filtered_responder_uses_event_handle_before_lookup() -> None:
    lookup = _StubLookup({})
    guard = AllowlistGuard(frozenset({"+15551234567"}), lookup=lookup)
    inner = _StubResponder()
    responder = FilteredResponder(inner, guard)

    events = [
        _message_event("evt_ok", "pho_usr_ok", handle="+1 (555) 123-4567"),
        _message_event("evt_no", "pho_usr_no", handle="+10000000000"),
        _message_event("evt_status", "pho_usr_line", event_type="message.delivered"),
    ]
    result = await responder.handle_batch(events)

    assert result == {
        "evt_ok": Disposition.HANDLED,
        "evt_no": Disposition.SKIPPED,
        "evt_status": Disposition.SKIPPED,
    }
    assert lookup.calls == []


async def test_photon_handle_lookup_caches_and_extracts_nested_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookup = PhotonHandleLookup(
        project_id="pho_prj_1",
        api_key="pho_sk_1",
        base_url="https://api.photon.codes",
        api_version="2026-07-01",
    )
    calls = 0

    async def fake_get_user(inp: GetUserInput) -> object:
        nonlocal calls
        calls += 1
        assert inp.path.user_id == "pho_usr_1"
        user = SimpleNamespace(handle="+1 (415) 555-0199")
        return SimpleNamespace(root=SimpleNamespace(root=user))

    monkeypatch.setattr(lookup._sdk.projects, "get_user", fake_get_user)
    try:
        assert await lookup.lookup_handle("pho_usr_1") == "+14155550199"
        assert await lookup.lookup_handle("pho_usr_1") == "+14155550199"
        assert calls == 1
    finally:
        await lookup.aclose()
