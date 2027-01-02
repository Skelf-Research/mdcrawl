"""HTTP fetching and HTML-to-Markdown conversion."""

from __future__ import annotations

import re
from urllib.parse import urlparse

import aiohttp
from bs4 import BeautifulSoup
from bs4.dammit import EncodingDetector
from markdownify import markdownify

from .config import get_settings


class FetchError(Exception):
    """Raised when a page cannot be fetched."""


def validate_url(url: str) -> str:
    """Return the URL if it is an absolute http(s) URL, else raise ValueError."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Not an absolute http(s) URL: {url!r}")
    return url


def _decode_undeclared(body: bytes) -> str:
    """Decode a body whose Content-Type names no charset.

    Uses the byte order mark, <meta charset> or XML declaration, else UTF-8.
    """
    data, encoding = EncodingDetector.strip_byte_order_mark(body)
    if encoding is None:
        encoding = EncodingDetector.find_declared_encoding(data, is_html=True)
        # A declaration readable as ASCII cannot be in UTF-16 or UTF-32.
        if encoding is None or encoding.startswith(("utf-16", "utf-32")):
            encoding = "utf-8"
    try:
        return data.decode(encoding, errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def decode_body(body: bytes, encoding: str | None) -> str:
    """Decode a body with the charset of its Content-Type, or None if it names none."""
    if encoding is None:
        return _decode_undeclared(body)
    return body.decode(encoding, errors="replace")


async def fetch_bytes(url: str) -> tuple[bytes, str | None]:
    """Fetch a URL and return (body_bytes, encoding).

    The encoding is None if the Content-Type header names no charset.

    Enforces the configured timeout and maximum size. Raises FetchError on
    network errors, non-2xx responses or oversized bodies.
    """
    settings = get_settings()
    validate_url(url)
    timeout = aiohttp.ClientTimeout(total=settings.fetch_timeout)
    headers = {"User-Agent": settings.user_agent}
    try:
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            async with session.get(url) as response:
                if response.status >= 400:
                    raise FetchError(f"HTTP {response.status} for {url}")
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.content.iter_chunked(65536):
                    size += len(chunk)
                    if size > settings.max_page_bytes:
                        raise FetchError(f"{url} is larger than {settings.max_page_bytes} bytes")
                    chunks.append(chunk)
                encoding = response.get_encoding() if response.charset else None
                return b"".join(chunks), encoding
    except FetchError:
        raise
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise FetchError(f"Could not fetch {url}: {str(exc) or type(exc).__name__}") from exc


async def fetch_text(url: str) -> str:
    """Fetch a URL and return the response body as text.

    Enforces the configured timeout and maximum size. Raises FetchError on
    network errors, non-2xx responses or oversized bodies.
    """
    body, encoding = await fetch_bytes(url)
    return decode_body(body, encoding)


_DROP_TAGS = ("script", "style", "noscript", "template", "svg", "iframe")


def html_to_markdown(html: str) -> str:
    """Convert an HTML document to Markdown.

    Scripts, styles and similar non-content elements are removed first. If the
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
