"""Background tasks (run by the arq worker): sitemap crawl, recursive crawl, structured extraction.

Each task fetches pages through ``MarkdownService``, so every crawled page ends
up in the Markdown cache and can be read back with ``/api/v1/hash/md/...``.
"""

from __future__ import annotations

import asyncio
import json
import re
import xml.etree.ElementTree as ET
import zlib
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup

from . import fetch
from .config import get_settings
from .services import MarkdownService, RawService
from .storage import url_hash

QUEUE_NAME = "mdcrawl:queue"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _convert(md: MarkdownService, url: str, refresh: bool) -> dict:
    try:
        await md.process_url(url, refresh=refresh)
        return {"url": url, "url_hash": url_hash(url), "status": "success"}
    except Exception as exc:  # noqa: BLE001 - one bad page must not stop a crawl
        return {"url": url, "status": "error", "error": str(exc)}


class _Robots:
    """robots.txt rules for one crawl, fetched once per origin."""

    def __init__(self):
        self.user_agent = get_settings().user_agent
        self._parsers: dict[str, asyncio.Task[RobotFileParser]] = {}

    async def _load(self, robots_url: str) -> RobotFileParser:
        parser = RobotFileParser(robots_url)
        try:
            body = await fetch.fetch_text(robots_url)
        except fetch.FetchError as exc:
            # RFC 9309: a missing robots.txt (4xx) allows crawling, while a
            # server or network error means the site should not be crawled.
            if exc.status is not None and 400 <= exc.status < 500:
                parser.allow_all = True
            else:
                parser.disallow_all = True
        else:
            parser.parse(body.splitlines())
        return parser

    async def allowed(self, url: str) -> bool:
        try:
            fetch.validate_url(url)
        except ValueError:
            # Let the normal conversion step report an invalid URL.
            return True
        robots_url = urljoin(url, "/robots.txt")
        if robots_url not in self._parsers:
            self._parsers[robots_url] = asyncio.create_task(self._load(robots_url))
        parser = await self._parsers[robots_url]
        return parser.can_fetch(self.user_agent, url)

    def skipped(self, url: str) -> dict:
        return {"url": url, "status": "skipped", "reason": "Disallowed by robots.txt"}


# --- Sitemap crawl ---------------------------------------------------------

_GZIP_MAGIC = b"\x1f\x8b"


def _decode_sitemap(raw: bytes, encoding: str, url: str, max_bytes: int) -> str:
    """Decode raw sitemap bytes, decompressing gzip payloads up to max_bytes."""
    if raw.startswith(_GZIP_MAGIC):
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            out = decomp.decompress(raw, max_bytes + 1)
            if len(out) <= max_bytes and not decomp.unconsumed_tail:
                out += decomp.flush(max_bytes + 1 - len(out))
        except zlib.error as exc:
            raise fetch.FetchError(f"Could not decompress gzipped sitemap {url}: {exc}") from exc
        if len(out) > max_bytes or decomp.unconsumed_tail:
            raise fetch.FetchError(f"Decompressed {url} is larger than {max_bytes} bytes")
        return out.decode("utf-8", errors="replace")
    return raw.decode(encoding, errors="replace")


class SitemapCrawler:
    def __init__(self, start_url: str, max_pages: int = 1000, concurrent_requests: int = 5):
        self.start_url = fetch.validate_url(start_url)
        self.domain = urlparse(start_url).netloc
        self.max_pages = max_pages
        self.semaphore = asyncio.Semaphore(concurrent_requests)

    async def find_sitemaps(self) -> tuple[list[str], str | None]:
        """Return discovered sitemap URLs and any body downloaded while discovering them."""
        try:
            robots = await fetch.fetch_text(urljoin(self.start_url, "/robots.txt"))
            found: list[str] = []
            for line in robots.splitlines():
                stripped = line.strip()
                if stripped.lower().startswith("sitemap:"):
                    url = stripped.split(":", 1)[1].strip()
                    if url and url not in found:
                        found.append(url)
            if found:
                return found, None
        except fetch.FetchError:
            pass
        candidate = urljoin(self.start_url, "/sitemap.xml")
        try:
            body = await fetch.fetch_text(candidate)
            return [candidate], body
        except fetch.FetchError:
            return [], None

    async def find_sitemap(self) -> tuple[str, str | None] | None:
        """Return the first discovered sitemap URL and any prefetched body."""
        urls, body = await self.find_sitemaps()
        return (urls[0], body) if urls else None

    async def collect_urls(
        self, sitemap_urls: str | list[str], prefetched_body: str | None = None
    ) -> tuple[list[str], int, list[dict]]:
        """Walk one or more sitemaps (and nested sitemap indexes) and return page URLs."""
        initial = [sitemap_urls] if isinstance(sitemap_urls, str) else list(sitemap_urls)
        first_url = initial[0] if initial else None
        pages: list[str] = []
        errors: list[dict] = []
        seen_sitemaps: set[str] = set()
        pending = deque(initial)
        while pending and len(pages) < self.max_pages:
            current = pending.popleft()
            if current in seen_sitemaps:
                continue
            seen_sitemaps.add(current)
            try:
                body = prefetched_body if current == first_url else None
                if body is None:
                    raw, encoding = await fetch.fetch_bytes(current)
                    body = _decode_sitemap(raw, encoding, current, get_settings().max_page_bytes)
                root = ET.fromstring(body)
            except (fetch.FetchError, ET.ParseError) as exc:
                errors.append(
                    {"url": current, "type": "sitemap", "status": "error", "error": str(exc)}
                )
                continue
            locs = [el.text.strip() for el in root.iter() if el.tag.endswith("loc") and el.text]
            if root.tag.endswith("sitemapindex"):
                pending.extend(locs)
            else:
                for loc in locs:
                    if loc not in pages and len(pages) < self.max_pages:
                        pages.append(loc)
        return pages, len(seen_sitemaps), errors

    async def crawl(self, refresh: bool = False) -> dict:
        sitemap_urls, prefetched_body = await self.find_sitemaps()
        if not sitemap_urls:
            return {"status": "error", "error": "No sitemap found", "start_url": self.start_url}
        urls, sitemaps_processed, errors = await self.collect_urls(sitemap_urls, prefetched_body)
        md = MarkdownService(self.domain)
        robots = _Robots()

        async def one(url: str) -> dict:
            async with self.semaphore:
                if not await robots.allowed(url):
                    return robots.skipped(url)
                return await _convert(md, url, refresh)

        results = await asyncio.gather(*(one(u) for u in urls))
        return {
            "start_url": self.start_url,
            "sitemap_url": sitemap_urls[0],
            "sitemap_urls": sitemap_urls,
            "sitemaps_processed": sitemaps_processed,
            "pages_processed": len(results),
            "max_pages": self.max_pages,
            "results": errors + list(results),
        }


# --- Recursive crawl -------------------------------------------------------


class RecursiveCrawler:
    """Breadth-first crawl of same-host links starting from one URL."""

    def __init__(
        self,
        start_url: str,
        max_pages: int = 100,
        concurrent_requests: int = 5,
        allowed_backward_links: bool = False,
    ):
        self.start_url = fetch.validate_url(start_url)
        parsed = urlparse(start_url)
        self.domain = parsed.netloc
        self.base_path = self._scope_base_path(parsed.path or "/")
        self.max_pages = max_pages
        self.allowed_backward_links = allowed_backward_links
        self.semaphore = asyncio.Semaphore(concurrent_requests)

    @staticmethod
    def _scope_base_path(path: str) -> str:
        if not path or path == "/":
            return "/"
        if path.endswith("/"):
            return path
        last = path.rsplit("/", 1)[-1]
        if re.search(r"\.[A-Za-z][A-Za-z0-9]{0,7}$", last):
            parent = path.rsplit("/", 1)[0]
            return f"{parent}/" if parent else "/"
        return path

    def is_in_scope(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or parsed.netloc != self.domain:
            return False
        if self.allowed_backward_links or self.base_path == "/":
            return True
        path = parsed.path or "/"
        if self.base_path.endswith("/"):
            return path.startswith(self.base_path)
        return path == self.base_path or path.startswith(f"{self.base_path}/")

    def extract_links(self, html: str, base_url: str) -> list[str]:
        links: list[str] = []
        for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            absolute = re.sub(r"#.*$", "", urljoin(base_url, href))
            if self.is_in_scope(absolute) and absolute not in links:
                links.append(absolute)
        return links

    async def _visit(self, url: str, refresh: bool, robots: _Robots) -> tuple[dict, list[str]]:
        async with self.semaphore:
            if not await robots.allowed(url):
                return robots.skipped(url), []
            result = await _convert(MarkdownService(self.domain), url, refresh)
            if result["status"] != "success":
                return result, []
            # The raw HTML was cached by MarkdownService, so this does not refetch.
            html = await RawService(self.domain).process_url(url)
            links = self.extract_links(html, url)
            result["found_urls"] = len(links)
            return result, links

    async def crawl(self, refresh: bool = False) -> dict:
        robots = _Robots()
        queue = deque([self.start_url])
        seen = {self.start_url}
        results: list[dict] = []
        while queue and len(results) < self.max_pages:
            batch = [queue.popleft() for _ in range(min(len(queue), self.max_pages - len(results)))]
            for result, links in await asyncio.gather(
                *(self._visit(u, refresh, robots) for u in batch)
            ):
                results.append(result)
                for link in links:
                    if link not in seen:
                        seen.add(link)
                        queue.append(link)
        return {
            "start_url": self.start_url,
            "base_path": self.base_path,
            "allowed_backward_links": self.allowed_backward_links,
            "max_pages": self.max_pages,
            "pages_crawled": len(results),
            "results": results,
        }


# --- Structured extraction -------------------------------------------------


async def extract_structured(
    url: str, prompt: str, json_schema: dict | None = None, refresh: bool = False
) -> dict:
    """Convert a page to Markdown and ask an OpenAI-compatible model to return JSON."""
    from openai import AsyncOpenAI

    settings = get_settings()
    md = MarkdownService.for_url(url)
    markdown = (await md.process_url(url, refresh=refresh))[: settings.llm_max_chars]
    if json_schema:
        response_format: dict[str, Any] = {
            "type": "json_schema",
            "json_schema": {"name": "structured_output", "schema": json_schema, "strict": True},
        }
    else:
        response_format = {"type": "json_object"}
    client = AsyncOpenAI()
    response = await client.chat.completions.create(
        model=settings.openai_model,
        messages=[
            {"role": "system", "content": f"{prompt}\n\nRespond with a single JSON object."},
            {"role": "user", "content": markdown},
        ],
        response_format=response_format,
    )
    return {
        "url": url,
        "url_hash": url_hash(url),
        "structured_output": json.loads(response.choices[0].message.content or "{}"),
        "model": settings.openai_model,
        "completion_time": _now(),
    }


# --- arq job functions and registry ---------------------------------------


async def sitemap_crawl(ctx: dict, url: str, **params: Any) -> dict:
    refresh = params.pop("refresh", False)
    return await SitemapCrawler(url, **params).crawl(refresh=refresh)


async def recursive_crawl(ctx: dict, url: str, **params: Any) -> dict:
    refresh = params.pop("refresh", False)
    return await RecursiveCrawler(url, **params).crawl(refresh=refresh)


async def structured_task(ctx: dict, url: str, **params: Any) -> dict:
    return await extract_structured(url, **params)


@dataclass(frozen=True)
class TaskSpec:
    name: str
    description: str
    function: Any
    parameters: dict[str, type | tuple[type, ...]]
    required: tuple[str, ...] = ()

    def validate(self, params: dict[str, Any]) -> dict[str, Any]:
        unknown = set(params) - set(self.parameters)
        if unknown:
            raise ValueError(f"Unknown parameter(s) for {self.name}: {', '.join(sorted(unknown))}")
        missing = [p for p in self.required if params.get(p) in (None, "")]
        if missing:
            raise ValueError(f"Missing required parameter(s) for {self.name}: {', '.join(missing)}")
        for key, value in params.items():
            expected = self.parameters[key]
            if value is not None and not isinstance(value, expected):
                raise ValueError(f"Parameter {key!r} has the wrong type")
        return params


TASKS: dict[str, TaskSpec] = {
    spec.name: spec
    for spec in (
        TaskSpec(
            "sitemap_crawl",
            "Find the site's sitemap (robots.txt or /sitemap.xml) and convert every listed page.",
            sitemap_crawl,
            {"max_pages": int, "concurrent_requests": int, "refresh": bool},
        ),
        TaskSpec(
            "recursive_crawl",
            "Follow links from a start URL (same host, same path prefix) and convert each page.",
            recursive_crawl,
            {
                "max_pages": int,
                "concurrent_requests": int,
                "allowed_backward_links": bool,
                "refresh": bool,
            },
        ),
        TaskSpec(
            "structured_task",
            "Convert a page to Markdown and extract JSON with an LLM using your prompt "
            "(and optional JSON schema).",
            structured_task,
            {"prompt": str, "json_schema": dict, "refresh": bool},
            required=("prompt",),
        ),
    )
}


def list_tasks() -> list[dict[str, Any]]:
    return [
        {
            "name": t.name,
            "description": t.description,
            "parameters": sorted(t.parameters),
            "required": list(t.required),
        }
        for t in TASKS.values()
    ]
