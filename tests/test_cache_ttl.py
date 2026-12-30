import sqlite3

import pytest

from mdcrawl import fetch
from mdcrawl.config import get_settings
from mdcrawl.services import MarkdownService, RawService


async def _set_age(service, seconds):
    store = await service.get_store()
    with sqlite3.connect(store.db_path) as conn:
        if seconds is None:
            conn.execute("UPDATE pages SET updated_at = NULL")
        else:
            conn.execute(
                "UPDATE pages SET updated_at = datetime('now', ?)", (f"-{seconds} seconds",)
            )


def _ttl(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("MDCRAWL_CACHE_TTL", raising=False)
    else:
        monkeypatch.setenv("MDCRAWL_CACHE_TTL", value)
    monkeypatch.setattr("mdcrawl.config.load_dotenv", lambda: None)
    get_settings.cache_clear()


async def _fetch_new(url):
    return "<html><body><p>新しい内容</p></body></html>"


async def _unexpected(url):
    raise AssertionError("fresh cached page was fetched again")


@pytest.mark.parametrize("service_cls", [RawService, MarkdownService])
async def test_stale_page_is_refetched_and_fresh_page_is_cached(site, monkeypatch, service_cls):
    _ttl(monkeypatch, "60")
    url = f"{site.base}/docs/a"
    service = service_cls.for_url(url)
    await service.process_url(url)
    first = await service.process_url(url)
    assert site.hits["/docs/a"] == 1

    raw = RawService(service.domain)
    await _set_age(raw, 120)
    await _set_age(service, 120)
    monkeypatch.setattr(fetch, "fetch_text", _fetch_new)
    changed = await service.process_url(url)
    assert "新しい内容" in changed and changed != first
    monkeypatch.setattr(fetch, "fetch_text", _unexpected)
    assert await service.process_url(url) == changed


@pytest.mark.parametrize("value", [None, "", "0"])
async def test_cache_never_expires_by_default(site, monkeypatch, value):
    _ttl(monkeypatch, value)
    url = f"{site.base}/docs/a"
    service = RawService.for_url(url)
    await service.process_url(url)
    await _set_age(service, 1000000)
    await service.process_url(url)
    assert site.hits["/docs/a"] == 1


@pytest.mark.parametrize("age", [120, None])
async def test_unchanged_refetch_renews_cache_time(site, monkeypatch, age):
    _ttl(monkeypatch, "60")
    url = f"{site.base}/docs/a"
    service = MarkdownService.for_url(url)
    content = await service.process_url(url)
    await _set_age(service, age)
    await _set_age(RawService(service.domain), age)
    assert await service.process_url(url) == content
    assert site.hits["/docs/a"] == 2
    assert await service.process_url(url) == content
    assert site.hits["/docs/a"] == 2


async def test_failed_refetch_keeps_old_entry(site, monkeypatch):
    _ttl(monkeypatch, "60")
    url = f"{site.base}/docs/a"
    service = RawService.for_url(url)
    await service.process_url(url)
    await _set_age(service, 120)

    async def fail(url):
        raise fetch.FetchError("unavailable")

    monkeypatch.setattr(fetch, "fetch_text", fail)
    with pytest.raises(fetch.FetchError):
        await service.process_url(url)
    store = await service.get_store()
    assert (await store.get_page(url)) is not None


@pytest.mark.parametrize("value", ["-1", "1.5", "20s"])
def test_invalid_cache_ttl(monkeypatch, value):
    _ttl(monkeypatch, value)
    with pytest.raises(ValueError, match="MDCRAWL_CACHE_TTL"):
        get_settings()
