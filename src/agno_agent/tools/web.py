"""Lightweight, SSRF-guarded webpage text fetcher with no external API keys."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

MAX_RESPONSE_BYTES = 512 * 1024  # 512 KiB
MAX_CONTENT_CHARS = 12_000
MAX_REDIRECTS = 3
REQUEST_TIMEOUT_SECONDS = 10.0
USER_AGENT = "AgnoPhotonAgent/0.1 (+https://photon.codes)"

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_ALLOWED_CONTENT_TYPES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "text/plain",
        "text/markdown",
        "application/json",
    }
)
_SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "template"})
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tr",
        "ul",
    }
)
_MULTISPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTINEWLINE_RE = re.compile(r"\n{3,}")

IPResolver = Callable[[str, int], Awaitable[list[str]]]


class _TextExtractor(HTMLParser):
    """Extract document title and readable text from HTML without third-party parsers."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._body_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in _SKIP_TAGS:
            self._skip_depth += 1
        elif lower == "title" and self._skip_depth == 0:
            self._in_title = True
        elif lower in _BLOCK_TAGS and self._skip_depth == 0:
            self._body_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower == "title":
            self._in_title = False
        elif lower in _BLOCK_TAGS and self._skip_depth == 0:
            self._body_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self._title_parts.append(data)
        else:
            self._body_parts.append(data)

    @property
    def title(self) -> str:
        return _MULTISPACE_RE.sub(" ", "".join(self._title_parts)).strip()

    @property
    def text(self) -> str:
        raw = "".join(self._body_parts)
        lines = [_MULTISPACE_RE.sub(" ", line).strip() for line in raw.splitlines()]
        joined = "\n".join(line for line in lines if line)
        return _MULTINEWLINE_RE.sub("\n\n", joined).strip()


def _is_public_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


async def _default_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos if info[4]]


@dataclass(frozen=True)
class _Target:
    """A validated URL and the public address the request must connect to."""

    url: str
    host: str
    address: str

    def request(self, http: httpx.AsyncClient) -> httpx.Request:
        """Build a request that connects to the validated address, not a fresh DNS answer.

        Pinning the address closes the DNS-rebinding gap between validation and connection.
        The Host header and TLS server name stay the original hostname, so virtual hosting
        and certificate checks behave as for a normal request.
        """
        parsed = urlparse(self.url)
        address = f"[{self.address}]" if ":" in self.address else self.address
        suffix = "" if parsed.port is None else f":{parsed.port}"
        return http.build_request(
            "GET",
            parsed._replace(netloc=address + suffix).geturl(),
            headers={"Host": self.host + suffix},
            extensions={"sni_hostname": self.host},
        )


async def _validate_public_url(url: str, resolve: IPResolver) -> tuple[_Target | None, str | None]:
    """Return ``(target, None)`` or ``(None, error_message)``."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        return None, "Only http and https URLs are supported."
    if parsed.username is not None or parsed.password is not None:
        return None, "URLs with embedded credentials are not allowed."
    host = parsed.hostname
    if not host:
        return None, "URL must include a hostname."
    if host.lower() in {"localhost", "localhost.localdomain"} or host.lower().endswith(".local"):
        return None, "Local and private network hosts are not allowed."
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None, f"Invalid hostname {host!r}."

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        addresses = await resolve(host, port)
    except OSError:
        return None, f"Could not resolve hostname {host!r}."

    if not addresses:
        return None, f"Could not resolve hostname {host!r}."
    if not all(_is_public_ip(addr) for addr in addresses):
        return None, "Private, loopback, or non-public network addresses are not allowed."
    return _Target(url=parsed.geturl(), host=host, address=addresses[0]), None


def _extract_content(body: str, content_type: str) -> tuple[str, str]:
    if content_type in {"text/html", "application/xhtml+xml"}:
        parser = _TextExtractor()
        parser.feed(body)
        parser.close()
        return parser.title, parser.text
    return "", body.strip()


async def fetch_webpage_with_client(
    url: str,
    *,
    client: httpx.AsyncClient | None = None,
    resolve: IPResolver = _default_resolver,
) -> dict[str, Any]:
    """Fetch readable text from a public webpage, enforcing SSRF and size limits."""
    target, error = await _validate_public_url(url, resolve)
    if error is not None or target is None:
        return {"ok": False, "error": error or "Invalid URL."}
    current_url = target.url

    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_SECONDS,
        follow_redirects=False,
        # Connect directly: a proxy would resolve the host itself and undo the address pinning
        # (and httpcore's HTTP proxy path drops the pinned TLS server name).
        trust_env=False,
        # Pooling is keyed by the pinned IP, so a redirect to another hostname on the same IP
        # could reuse a TLS session verified for the first one; open a connection per hop.
        limits=httpx.Limits(max_keepalive_connections=0),
        headers={"User-Agent": USER_AGENT, "Accept": "text/html, text/plain;q=0.9, */*;q=0.1"},
    )
    try:
        for _ in range(MAX_REDIRECTS + 1):
            response = await http.send(target.request(http), stream=True)
            try:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location", "").strip()
                    if not location:
                        return {"ok": False, "error": "Redirect response had no Location header."}
                    next_url = urljoin(current_url, location)
                    validated, err = await _validate_public_url(next_url, resolve)
                    if err is not None or validated is None:
                        return {"ok": False, "error": err or "Blocked redirect target."}
                    target = validated
                    current_url = target.url
                    continue

                if response.status_code >= 400:
                    return {
                        "ok": False,
                        "url": current_url,
                        "error": f"Remote server returned HTTP {response.status_code}.",
                    }

                raw_ctype = response.headers.get("content-type", "text/plain")
                media_type = raw_ctype.split(";", 1)[0].strip().lower()
                if media_type not in _ALLOWED_CONTENT_TYPES:
                    return {
                        "ok": False,
                        "url": current_url,
                        "error": f"Unsupported content type: {media_type}.",
                    }

                chunks: list[bytes] = []
                total = 0
                truncated_bytes = False
                async for chunk in response.aiter_bytes():
                    remaining = MAX_RESPONSE_BYTES - total
                    if remaining <= 0:
                        truncated_bytes = True
                        break
                    if len(chunk) > remaining:
                        chunks.append(chunk[:remaining])
                        truncated_bytes = True
                        break
                    chunks.append(chunk)
                    total += len(chunk)

                encoding = response.encoding or "utf-8"
                decoded = b"".join(chunks).decode(encoding, errors="replace")
                title, text = _extract_content(decoded, media_type)
                truncated = truncated_bytes or len(text) > MAX_CONTENT_CHARS
                content = text[:MAX_CONTENT_CHARS]
                return {
                    "ok": True,
                    "url": current_url,
                    "title": title,
                    "content": content,
                    "truncated": truncated,
                }
            finally:
                await response.aclose()

        return {"ok": False, "url": current_url, "error": "Too many redirects."}
    except httpx.TimeoutException:
        return {"ok": False, "url": current_url, "error": "Request timed out."}
    except httpx.HTTPError:
        return {"ok": False, "url": current_url, "error": "Network error while fetching the page."}
    finally:
        if owns_client:
            await http.aclose()


async def fetch_webpage(url: str) -> dict[str, Any]:
    """Fetch readable text from a public HTTP or HTTPS webpage URL.

    Use this tool when the user shares a link and asks you to read, summarize,
    or answer questions about it. Private or local network URLs are blocked.

    Args:
        url: Public ``http://`` or ``https://`` URL to fetch.

    Returns:
        Dictionary containing ``ok``, ``url``, ``title``, ``content``, and ``truncated``
        on success, or ``ok: False`` and ``error`` on failure.
    """
    return await fetch_webpage_with_client(url)
