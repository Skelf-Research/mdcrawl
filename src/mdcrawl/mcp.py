"""MCP server exposing mdcrawl tools to agents over stdio."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
from collections.abc import Awaitable, Callable, Iterable
from typing import Any
from urllib.parse import urlparse

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .config import Settings, get_settings
from .fetch import FetchError, validate_url
from .services import MarkdownService

UrlValidator = Callable[[str], Awaitable[None]]
Resolver = Callable[[str, int], Awaitable[Iterable[str]]]

_HASH_RE = re.compile(r"^[0-9a-f]{32}$")


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip.is_global


async def _resolve(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def ensure_public_url(url: str, resolver: Resolver | None = None) -> None:
    """Refuse URLs that are not public http or https addresses.

    Hostnames are resolved and every resulting address must be global.
    This blocks loopback, private, link local and reserved targets,
    including hostnames that resolve to them.
    """
    validate_url(url)
    parsed = urlparse(url)
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed")
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host or host == "localhost" or host.endswith(".localhost"):
        raise ValueError(f"Refusing non public URL: {url}")
    try:
        addresses: Iterable[str] = [str(ipaddress.ip_address(host))]
    except ValueError:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            addresses = await (resolver or _resolve)(host, port)
        except (OSError, UnicodeError) as exc:
            raise ValueError(f"Could not resolve host for URL: {url}") from exc
    addresses = list(addresses)
    if not addresses or not all(_is_public(address) for address in addresses):
        raise ValueError(f"Refusing non public URL: {url}")


def _truncate(text: str, max_chars: int) -> str:
    if max_chars < 1:
        raise ToolError("max_chars must be at least 1")
    if len(text) <= max_chars:
        return text
    marker = "\n\n[truncated]"
    if max_chars <= len(marker):
        return text[:max_chars]
    return text[: max_chars - len(marker)] + marker


def _content(page: Any) -> str:
    if isinstance(page, str):
        return page
    if isinstance(page, dict):
        return str(page.get("content") or "")
    return str(getattr(page, "content", "") or "")


def create_server(
    server_url: str | None = None,
    *,
    settings: Settings | None = None,
    url_validator: UrlValidator | None = None,
    client: Any | None = None,
) -> MCPServer:
    """Build the MCP server.

    Without a server URL, fetch_markdown runs in this process. With a
    server URL, every tool talks to that mdcrawl server through the
    Python client, which is also required for crawls, cached reads and
    extraction.
    """
    settings = settings or get_settings()
    base_url = server_url or settings.server_url
    if client is None and base_url:
        from mdcrawl_client import AsyncMdcrawlClient

        api_key = os.environ.get("MDCRAWL_API_KEY")
        if not api_key and settings.api_keys:
            api_key = settings.api_keys[0]
        client = AsyncMdcrawlClient(base_url, api_key=api_key)
    validate = url_validator or ensure_public_url
    server = MCPServer("mdcrawl")

    async def checked(url: str) -> None:
        try:
            await validate(url)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    def require_client() -> Any:
        if client is None:
            raise ToolError(
                "This tool needs a running mdcrawl server. Pass --url or set MDCRAWL_URL."
            )
        return client

    @server.tool()
    async def fetch_markdown(url: str, max_chars: int = 50000) -> str:
        """Fetch one public web page and return its Markdown content."""
        await checked(url)
        try:
            if client is not None:
                page = await client.markdown(url)
            else:
                service = MarkdownService.for_url(url)
                page = await service.process_url(url, url_validator=checked)
        except ToolError:
            raise
        except (FetchError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return _truncate(_content(page), max_chars)

    @server.tool()
    async def crawl_site(
        url: str, max_pages: int = 20, strategy: str = "sitemap"
    ) -> list[dict[str, Any]]:
        """Crawl a public site and list the pages stored by the server.

        Strategy is sitemap or recursive. Read a listed page with
        read_cached using its hash.
        """
        if strategy not in ("sitemap", "recursive"):
            raise ToolError("strategy must be sitemap or recursive")
        await checked(url)
        remote = require_client()
        pages = min(max(1, max_pages), settings.mcp_max_pages)
        task = await remote.run_task(f"{strategy}_crawl", url, {"max_pages": pages})
        results = task.get("results", []) if isinstance(task, dict) else []
        return [
            {
                "url": result.get("url"),
                "hash": result.get("url_hash") or result.get("hash"),
                "title": result.get("title"),
            }
            for result in results
            if isinstance(result, dict) and result.get("url")
        ]

    @server.tool()
    async def read_cached(hash: str, max_chars: int = 50000) -> str:
        """Read a page already stored by the server, by its hash."""
        remote = require_client()
        if not _HASH_RE.match(hash):
            raise ToolError("hash must be a 32 character hex digest")
        page = await remote.get_by_hash(hash)
        if page is None:
            raise ToolError(f"No cached page for hash: {hash}")
        return _truncate(_content(page), max_chars)

    @server.tool()
    async def extract(
        url: str, prompt: str, schema: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Extract structured data from a public page using a prompt."""
        await checked(url)
        remote = require_client()
        parameters: dict[str, Any] = {"prompt": prompt}
        if schema is not None:
            parameters["json_schema"] = schema
        task = await remote.run_task("structured_task", url, parameters)
        if isinstance(task, dict) and isinstance(task.get("result"), dict):
            return task["result"]
        return task if isinstance(task, dict) else {"result": task}

    return server


def run_mcp(server_url: str | None = None) -> None:
    """Run the MCP server on stdio."""
    create_server(server_url).run()
