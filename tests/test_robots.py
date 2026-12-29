import dataclasses

import pytest

from mdcrawl import tasks
from mdcrawl.config import get_settings
from mdcrawl.tasks import RecursiveCrawler, SitemapCrawler


def crawler(kind: str, base: str):
    return SitemapCrawler(base + "/") if kind == "sitemap" else RecursiveCrawler(base + "/")


@pytest.mark.parametrize("kind", ["sitemap", "recursive"])
async def test_crawler_skips_pages_disallowed_by_robots(site, kind):
    base = site.base
    site.robots_override = (
        200,
        f"User-agent: *\nDisallow: /\n\nUser-agent: mdcrawl\nDisallow: /docs/\n"
        f"Allow: /docs/b\n\nSitemap: {base}/sitemap_index.xml\n",
    )
    result = await crawler(kind, base).crawl()
    statuses = {r["url"]: r["status"] for r in result["results"]}
    assert statuses[base + "/"] == "success"
    assert "/docs/a" not in site.hits
    if kind == "sitemap":
        assert statuses[base + "/docs/a"] == "skipped"
    else:
        assert statuses[base + "/docs/"] == "skipped"
        assert statuses[base + "/other"] == "success"
        assert "/docs/" not in site.hits


@pytest.mark.parametrize("kind", ["sitemap", "recursive"])
async def test_crawler_skips_disallowed_cached_pages(site, kind):
    base = site.base
    await crawler(kind, base).crawl()
    before = dict(site.hits)
    site.robots_override = (
        200,
        f"User-agent: *\nDisallow: /\n\nSitemap: {base}/sitemap_index.xml\n",
    )
    result = await crawler(kind, base).crawl(refresh=False)
    pages = [r for r in result["results"] if r.get("type") != "sitemap"]
    assert pages
    assert all(r["status"] == "skipped" for r in pages)
    for path in ("/", "/docs/", "/docs/a", "/other"):
        assert site.hits.get(path) == before.get(path)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(404, "success"), (410, "success"), (500, "skipped"), (503, "skipped")],
)
async def test_recursive_crawl_robots_http_errors(site, status, expected):
    site.robots_override = (status, "unavailable")
    result = await RecursiveCrawler(site.base + "/", max_pages=1).crawl()
    assert result["results"][0]["status"] == expected
    assert site.hits.get("/", 0) == (1 if expected == "success" else 0)


async def test_robots_are_loaded_once_per_origin(monkeypatch):
    calls = []

    async def fake_fetch(url):
        calls.append(url)
        if url == "http://one.example/robots.txt":
            return "# Regeln für 日本語\nUser-agent: *\nDisallow: /é/\n"
        return ""

    monkeypatch.setattr(tasks.fetch, "fetch_text", fake_fetch)
    robots = tasks._Robots()
    assert not await robots.allowed("http://one.example/é/a?x=1")
    assert await robots.allowed("http://one.example/public")
    assert await robots.allowed("http://two.example/é/a")
    assert await robots.allowed("not a url")
    assert calls == ["http://one.example/robots.txt", "http://two.example/robots.txt"]


async def test_robots_use_configured_user_agent(site, monkeypatch):
    settings = dataclasses.replace(get_settings(), user_agent="custombot/1.0")
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    site.robots_override = (200, "User-agent: custombot\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    result = await RecursiveCrawler(site.base + "/", max_pages=1).crawl()
    assert result["results"][0]["status"] == "skipped"
