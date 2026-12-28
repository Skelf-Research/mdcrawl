"""Content services: fetch a URL once, cache the result per domain.

Each service turns a URL into content (raw HTML, Markdown, ...) and stores it
in its own PageStore, so repeat requests are served from cache.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from urllib.parse import urlparse

from . import fetch
from .config import get_settings
from .storage import PageStore, PageStoreConfig, url_hash


class ContentService(ABC):
    """Base class for a per domain, cached URL processor."""

    name: str
    description: str

    def __init__(self, domain: str):
        self.domain = domain
        self._store: PageStore | None = None

    @classmethod
    def for_url(cls, url: str) -> ContentService:
        return cls(urlparse(fetch.validate_url(url)).netloc)

    async def get_store(self) -> PageStore:
        if self._store is None:
            config = PageStoreConfig(db_path=get_settings().data_dir)
            self._store = await PageStore.create(f"{self.domain}_{self.name}", config)
        return self._store

    async def process_url(
        self,
        url: str,
        refresh: bool = False,
        url_validator: fetch.UrlValidator | None = None,
    ) -> str:
        """Return the processed content for a URL, using the cache unless refresh is set."""
        store = await self.get_store()
        if not refresh:
            cached = await store.get_page(url)
            if cached is not None:
                return cached["content"]
        content = await self._produce(url, refresh, url_validator)
        await store.create_or_update_page(url, content)
        return content

    async def get_by_hash(self, page_hash: str) -> dict | None:
        store = await self.get_store()
        return await store.get_page_by_hash(page_hash)

    @abstractmethod
    async def _produce(
        self, url: str, refresh: bool, url_validator: fetch.UrlValidator | None = None
    ) -> str: ...


class RawService(ContentService):
    name = "raw"
    description = "Fetch a URL and return the raw HTML."

    async def _produce(
        self, url: str, refresh: bool, url_validator: fetch.UrlValidator | None = None
    ) -> str:
        return await fetch.fetch_text(url, url_validator=url_validator)


class MarkdownService(ContentService):
    name = "md"
    description = "Fetch a URL and return its content as Markdown."

    async def _produce(
        self, url: str, refresh: bool, url_validator: fetch.UrlValidator | None = None
    ) -> str:
        html = await RawService(self.domain).process_url(
            url, refresh=refresh, url_validator=url_validator
        )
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
