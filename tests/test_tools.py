"""Unit tests for get_current_time and SSRF-guarded fetch_webpage tools."""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from agno_agent.tools.time import get_current_time
from agno_agent.tools.web import MAX_CONTENT_CHARS, fetch_webpage_with_client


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
def test_fetch_webpage_blocks_unsafe_urls_and_private_ips(
    url: str, resolved_ips: list[str]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Network request should not have been sent for {request.url}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = fetch_webpage_with_client(
            url,
            client=client,
            resolve=lambda _host, _port: resolved_ips,
        )
    finally:
        client.close()

    assert result["ok"] is False
    assert "error" in result


def test_fetch_webpage_extracts_html_title_and_body_without_scripts() -> None:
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

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = fetch_webpage_with_client(
            "https://photon.codes/",
            client=client,
            resolve=lambda _host, _port: ["93.184.216.34"],
        )
    finally:
        client.close()

    assert result["ok"] is True
    assert result["title"] == "Photon Docs"
    assert "Welcome to Photon" in result["content"]
    assert "Connect AI agents" in result["content"]
    assert "ignored" not in result["content"]
    assert "display: none" not in result["content"]
    assert result["truncated"] is False


def test_fetch_webpage_blocks_redirect_to_private_network() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "public.example":
            return httpx.Response(
                302, headers={"location": "http://169.254.169.254/latest/meta-data/"}
            )
        raise AssertionError("Should never follow redirect to metadata IP")

    def resolve(host: str, _port: int) -> list[str]:
        if host == "public.example":
            return ["93.184.216.34"]
        return ["169.254.169.254"]

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = fetch_webpage_with_client(
            "https://public.example/go",
            client=client,
            resolve=resolve,
        )
    finally:
        client.close()

    assert result["ok"] is False
    assert "not allowed" in result["error"].lower()


def test_fetch_webpage_rejects_binary_and_truncates_large_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/pdf":
            return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
        return httpx.Response(
            200,
            headers={"content-type": "text/plain"},
            text="A" * (MAX_CONTENT_CHARS + 500),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        pdf_res = fetch_webpage_with_client(
            "https://example.com/pdf",
            client=client,
            resolve=lambda _host, _port: ["93.184.216.34"],
        )
        big_res = fetch_webpage_with_client(
            "https://example.com/big",
            client=client,
            resolve=lambda _host, _port: ["93.184.216.34"],
        )
    finally:
        client.close()

    assert pdf_res["ok"] is False
    assert "Unsupported content type" in pdf_res["error"]
    assert big_res["ok"] is True
    assert big_res["truncated"] is True
    assert len(big_res["content"]) == MAX_CONTENT_CHARS
