"""Synchronous URL services: fetch a page (``raw``) or convert it to Markdown (``md``).

Results are cached per domain and service in SQLite (see ``storage``).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from urllib.parse import urlparse

from . import fetch
from .config import get_settings
from .storage import PageStore, PageStoreConfig, url_hash


def _is_stale(updated_at: str | None, ttl: int) -> bool:
    """Return whether a cached page has reached the TTL. SQLite stores UTC times."""
    if ttl == 0:
        return False
    if not updated_at:
        return True
    try:
        updated = datetime.fromisoformat(updated_at)
    except ValueError:
        return True
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - updated).total_seconds() >= ttl


class ContentService(ABC):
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

    async def process_url(self, url: str, refresh: bool = False) -> str:
        """Return the processed content for a URL, using the cache unless refresh is set."""
        store = await self.get_store()
        if not refresh:
            cached = await store.get_page(url)
            if cached is not None and not _is_stale(cached["updated_at"], get_settings().cache_ttl):
                return cached["content"]
        content = await self._produce(url, refresh)
        if get_settings().cache_ttl:
            await store.create_or_update_page(url, content, touch=True)
        else:
            await store.create_or_update_page(url, content)
        return content

    async def get_by_hash(self, page_hash: str) -> dict | None:
        store = await self.get_store()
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
