"""HTTP fetching and HTML to Markdown conversion."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from urllib.parse import urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup
from markdownify import markdownify

from .config import get_settings

UrlValidator = Callable[[str], Awaitable[None]]
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_MAX_REDIRECTS = 10


class FetchError(Exception):
    """Raised when a page cannot be fetched."""


def validate_url(url: str) -> str:
    """Return the URL if it is an absolute http(s) URL, else raise ValueError."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Not an absolute http(s) URL: {url!r}")
    return url


async def fetch_text(url: str, url_validator: UrlValidator | None = None) -> str:
    """Fetch a URL and return the response body as text.

    Enforces the configured timeout and maximum size. Raises FetchError on
    network errors, non 2xx responses or oversized bodies. When a URL
    validator is given it runs for the first URL and every redirect
    target before that target is requested.
    """
    settings = get_settings()
    validate_url(url)
    if url_validator is not None:
        await url_validator(url)
    timeout = aiohttp.ClientTimeout(total=settings.fetch_timeout)
    headers = {"User-Agent": settings.user_agent}
    current = url
    try:
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            for _ in range(_MAX_REDIRECTS + 1):
                async with session.get(current, allow_redirects=False) as response:
                    location = response.headers.get("Location")
                    if response.status in _REDIRECT_STATUSES and location:
                        current = urljoin(current, location)
                        validate_url(current)
                        if url_validator is not None:
                            await url_validator(current)
                        continue
                    if response.status >= 400:
                        raise FetchError(f"HTTP {response.status} for {current}")
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > settings.max_page_bytes:
                            raise FetchError(
                                f"{current} is larger than {settings.max_page_bytes} bytes"
                            )
                        chunks.append(chunk)
                    encoding = response.get_encoding() if response.charset else "utf-8"
                    return b"".join(chunks).decode(encoding, errors="replace")
            raise FetchError(f"Too many redirects for {url}")
    except FetchError:
        raise
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise FetchError(f"Could not fetch {url}: {str(exc) or type(exc).__name__}") from exc


_DROP_TAGS = ("script", "style", "noscript", "template", "svg", "iframe")


def html_to_markdown(html: str) -> str:
    """Convert an HTML document to Markdown.

    Scripts, styles and similar non content elements are removed first. If the
    page marks its main content (<main>, role="main", or a single <article>),
    only that part is converted; otherwise the <body> (or whole document) is.
    """
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(_DROP_TAGS):
        tag.decompose()
    articles = soup.find_all("article")
    root = (
        soup.find("main")
        or soup.find(attrs={"role": "main"})
        or (articles[0] if len(articles) == 1 else None)
        or soup.body
        or soup
    )
    text = markdownify(str(root), heading_style="ATX", bullets="-")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"
