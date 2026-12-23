"""Synchronous URL services: fetch a page (``raw``) or convert it to Markdown (``md``).

Results are cached per domain and service in SQLite (see ``storage``).
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from urllib.parse import urlparse

from . import fetch
from .config import get_settings
from .storage import PageStore, PageStoreConfig, url_hash

# host[:port] as it appears in a URL's netloc (hostname, IPv4 or [IPv6])
_DOMAIN_RE = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
    r"|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?$"
)
_HASH_RE = re.compile(r"^[0-9a-f]{32}$")


def is_valid_domain(domain: str) -> bool:
    """True if ``domain`` looks like a URL netloc (host with optional port)."""
    return len(domain) <= 260 and bool(_DOMAIN_RE.match(domain))


def is_valid_hash(page_hash: str) -> bool:
    """True if ``page_hash`` is an MD5 hex digest."""
    return bool(_HASH_RE.match(page_hash))


class ContentService(ABC):
    name: str
    description: str

    def __init__(self, domain: str):
        self.domain = domain
        self._store: PageStore | None = None

    @classmethod
    def for_url(cls, url: str) -> ContentService:
        return cls(urlparse(fetch.validate_url(url)).netloc)

    def _store_config(self) -> PageStoreConfig:
        return PageStoreConfig(db_path=get_settings().data_dir)

    async def get_store(self) -> PageStore:
        """Return the store for this domain, creating its file if needed."""
        if self._store is None:
            self._store = await PageStore.create(f"{self.domain}_{self.name}", self._store_config())
        return self._store

    def existing_store(self) -> PageStore | None:
        """Return the store only if it already exists (reads never create files)."""
        if self._store is None:
            name = f"{self.domain}_{self.name}"
            self._store = PageStore.open_existing(name, self._store_config())
        return self._store

    async def process_url(self, url: str, refresh: bool = False) -> str:
        """Return the processed content for a URL, using the cache unless refresh is set."""
        if not refresh:
            existing = self.existing_store()
            if existing is not None:
                cached = await existing.get_page(url)
                if cached is not None:
                    return cached["content"]
        content = await self._produce(url, refresh)
        # Only create the cache file once there is content to store.
        store = await self.get_store()
        await store.create_or_update_page(url, content)
        return content

    async def get_by_hash(self, page_hash: str) -> dict | None:
        if not is_valid_domain(self.domain) or not is_valid_hash(page_hash):
            return None
        store = self.existing_store()
        if store is None:
            return None
        return await store.get_page_by_hash(page_hash)

    @abstractmethod
    async def _produce(self, url: str, refresh: bool) -> str: ...


class RawService(ContentService):
    name = "raw"
    description = "Fetch a URL and return the raw HTML."

    async def _produce(self, url: str, refresh: bool) -> str:
        return await fetch.fetch_text(url)


class MarkdownService(ContentService):
    name = "md"
    description = "Fetch a URL and return its content as Markdown."

    async def _produce(self, url: str, refresh: bool) -> str:
        html = await RawService(self.domain).process_url(url, refresh=refresh)
        return fetch.html_to_markdown(html)


SERVICES: dict[str, type[ContentService]] = {s.name: s for s in (RawService, MarkdownService)}


def get_service(name: str) -> type[ContentService]:
    try:
        return SERVICES[name]
    except KeyError:
        raise KeyError(f"Unknown service {name!r}. Available: {', '.join(SERVICES)}") from None


def list_services() -> list[dict[str, str]]:
    return [{"name": s.name, "description": s.description} for s in SERVICES.values()]


def describe(service: str, url: str, content: str) -> dict:
    """Standard JSON body for a processed page."""
    return {"service": service, "url": url, "url_hash": url_hash(url), "content": content}
