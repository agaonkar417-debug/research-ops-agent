"""fetch_url: a local web-page reader, used when Anthropic's server-side web tools aren't available
(the Gemini backend, or --no-web). Refuses non-HTTP(S) URLs and private/loopback addresses, so a
hosted copy of the agent can't be pointed at its own internal network."""

from __future__ import annotations

import asyncio
import html
import ipaddress
import re
import socket
import urllib.request
from urllib.parse import urlparse

from .base import Tool, ToolError

MAX_CHARS = 20_000


def _check_public(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ToolError("only http(s) URLs are allowed")
    try:
        infos = socket.getaddrinfo(u.hostname, None)
    except socket.gaierror as e:
        raise ToolError(f"cannot resolve {u.hostname}: {e}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ToolError(f"refusing to fetch a non-public address ({ip})")


def _to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", raw)
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _fetch(url: str) -> str:
    _check_public(url)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (research-ops-agent)"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        _check_public(resp.geturl())  # after redirects
        ctype = resp.headers.get("content-type", "")
        body = resp.read(3_000_000).decode(resp.headers.get_content_charset() or "utf-8", errors="replace")
    text = _to_text(body) if "html" in ctype or body.lstrip().startswith("<") else body
    return text[:MAX_CHARS] + (f"\n[truncated at {MAX_CHARS} chars]" if len(text) > MAX_CHARS else "")


def web_tools_local() -> list[Tool]:
    async def fetch_url(a):
        try:
            return await asyncio.to_thread(_fetch, a["url"])
        except ToolError:
            raise
        except Exception as e:
            raise ToolError(f"fetch failed: {type(e).__name__}: {e}")

    return [Tool("fetch_url",
                 "Fetch a public web page and return its text (HTML stripped, up to 20,000 characters). "
                 "Use it for pricing pages, docs, changelogs. Cite the URL.",
                 {"type": "object", "additionalProperties": False, "required": ["url"],
                  "properties": {"url": {"type": "string", "description": "Full http(s) URL"}}},
                 fetch_url, writes=False)]
