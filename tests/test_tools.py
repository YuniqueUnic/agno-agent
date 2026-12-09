"""Unit tests for get_current_time and SSRF-guarded fetch_webpage tools."""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from agno_agent.tools.time import get_current_time
from agno_agent.tools.web import MAX_CONTENT_CHARS, IPResolver, fetch_webpage_with_client


def _resolver(addresses: list[str]) -> IPResolver:
    async def resolve(_host: str, _port: int) -> list[str]:
        return addresses

    return resolve


def test_get_current_time_default_and_valid_zone() -> None:
    utc_result = get_current_time()
    assert utc_result["time_zone"] == "UTC"
    assert datetime.fromisoformat(utc_result["iso"]).tzinfo is not None

    tokyo_result = get_current_time("Asia/Tokyo")
    assert tokyo_result["time_zone"] == "Asia/Tokyo"
    assert "+09:00" in tokyo_result["iso"]


def test_get_current_time_invalid_zone_falls_back_to_utc() -> None:
    result = get_current_time("Mars/Olympus_Mons")
    assert result["time_zone"] == "UTC"


@pytest.mark.parametrize(
    "url,resolved_ips",
    [
        ("file:///etc/passwd", ["93.184.216.34"]),
        ("ftp://example.com/file.txt", ["93.184.216.34"]),
        ("https://user:pass@example.com/", ["93.184.216.34"]),
        ("http://localhost:8000/health", ["127.0.0.1"]),
        ("http://printer.local/", ["93.184.216.34"]),
        ("http://127.0.0.1/secret", ["127.0.0.1"]),
        ("http://169.254.169.254/latest/meta-data/", ["169.254.169.254"]),
        ("http://10.0.0.5/internal", ["10.0.0.5"]),
        ("http://192.168.1.1/admin", ["192.168.1.1"]),
        ("http://[::1]/", ["::1"]),
        ("https://evil.example/", ["::ffff:127.0.0.1"]),
        ("https://mixed.example/", ["93.184.216.34", "10.0.0.1"]),
    ],
)
async def test_fetch_webpage_blocks_unsafe_urls_and_private_ips(
    url: str, resolved_ips: list[str]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Network request should not have been sent for {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result = await fetch_webpage_with_client(
            url,
            client=client,
            resolve=_resolver(resolved_ips),
        )
    finally:
        await client.aclose()

    assert result["ok"] is False
    assert "error" in result


async def test_fetch_webpage_extracts_html_title_and_body_without_scripts() -> None:
    html = """
    <html>
      <head>
        <title>Photon Docs</title>
        <style>.hidden { display: none; }</style>
        <script>console.log("ignored");</script>
      </head>
      <body>
        <h1>Welcome to Photon</h1>
        <p>Connect AI agents to iMessage and WhatsApp.</p>
      </body>
    </html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result = await fetch_webpage_with_client(
            "https://photon.codes/",
            client=client,
            resolve=_resolver(["93.184.216.34"]),
        )
    finally:
        await client.aclose()

    assert result["ok"] is True
    assert result["title"] == "Photon Docs"
    assert "Welcome to Photon" in result["content"]
    assert "Connect AI agents" in result["content"]
    assert "ignored" not in result["content"]
    assert "display: none" not in result["content"]
    assert result["truncated"] is False


async def test_fetch_webpage_blocks_redirect_to_private_network() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "public.example":
            return httpx.Response(
                302, headers={"location": "http://169.254.169.254/latest/meta-data/"}
            )
        raise AssertionError("Should never follow redirect to metadata IP")

    async def resolve(host: str, _port: int) -> list[str]:
        if host == "public.example":
            return ["93.184.216.34"]
        return ["169.254.169.254"]

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result = await fetch_webpage_with_client(
            "https://public.example/go",
            client=client,
            resolve=resolve,
        )
    finally:
        await client.aclose()

    assert result["ok"] is False
    assert "not allowed" in result["error"].lower()


async def test_fetch_webpage_rejects_binary_and_truncates_large_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pdf":
            return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
        return httpx.Response(
            200,
            headers={"content-type": "text/plain"},
            text="A" * (MAX_CONTENT_CHARS + 500),
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        pdf_res = await fetch_webpage_with_client(
            "https://example.com/pdf",
            client=client,
            resolve=_resolver(["93.184.216.34"]),
        )
        big_res = await fetch_webpage_with_client(
            "https://example.com/big",
            client=client,
            resolve=_resolver(["93.184.216.34"]),
        )
    finally:
        await client.aclose()

    assert pdf_res["ok"] is False
    assert "Unsupported content type" in pdf_res["error"]
    assert big_res["ok"] is True
    assert big_res["truncated"] is True
    assert len(big_res["content"]) == MAX_CONTENT_CHARS


async def test_fetch_webpage_connects_to_the_validated_address() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="ok")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result = await fetch_webpage_with_client(
            "https://example.com:8443/page?q=1",
            client=client,
            resolve=_resolver(["2606:2800:220:1::1"]),
        )
    finally:
        await client.aclose()

    assert result == {
        "ok": True,
        "url": "https://example.com:8443/page?q=1",
        "title": "",
        "content": "ok",
        "truncated": False,
    }
    (request,) = seen
    assert str(request.url) == "https://[2606:2800:220:1::1]:8443/page?q=1"
    assert request.headers["host"] == "example.com:8443"
    assert request.extensions["sni_hostname"] == "example.com"


async def test_fetch_webpage_repins_each_redirect_and_encodes_idna() -> None:
    seen: list[tuple[str, str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers["host"], request.extensions["sni_hostname"]))
        if len(seen) == 1:
            return httpx.Response(302, headers={"location": "https://next.example/next"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="ok")

    async def resolve(host: str, _port: int) -> list[str]:
        return {"xn--bcher-kva.example": ["93.184.216.34"], "next.example": ["93.184.216.35"]}[host]

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result = await fetch_webpage_with_client(
            "http://bücher.example/go", client=client, resolve=resolve
        )
    finally:
        await client.aclose()

    assert result["ok"] is True
    assert seen == [
        ("http://93.184.216.34/go", "xn--bcher-kva.example", "xn--bcher-kva.example"),
        ("https://93.184.216.35/next", "next.example", "next.example"),
    ]
