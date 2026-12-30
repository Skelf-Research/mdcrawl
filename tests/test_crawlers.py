import gzip

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from mdcrawl.services import MarkdownService
from mdcrawl.storage import url_hash
from mdcrawl.tasks import TASKS, RecursiveCrawler, SitemapCrawler


async def test_recursive_crawl_stays_in_scope(site):
    result = await RecursiveCrawler(f"{site.base}/docs/").crawl()
    urls = {r["url"] for r in result["results"]}
    assert urls == {f"{site.base}/docs/", f"{site.base}/docs/a", f"{site.base}/docs/b"}
    assert all(r["status"] == "success" for r in result["results"])
    # each page is fetched once even though we need both Markdown and links
    assert site.hits["/docs/"] == 1


async def test_recursive_crawl_backward_links_and_max_pages(site):
    result = await RecursiveCrawler(
        f"{site.base}/docs/", allowed_backward_links=True, max_pages=10
    ).crawl()
    assert f"{site.base}/" in {r["url"] for r in result["results"]}
    assert "https://elsewhere.example/" not in {r["url"] for r in result["results"]}

    limited = await RecursiveCrawler(f"{site.base}/", max_pages=2).crawl()
    assert limited["pages_crawled"] == 2


async def test_sitemap_crawl_follows_index_and_caches_pages(site):
    result = await SitemapCrawler(site.base).crawl()
    assert result["sitemap_url"] == f"{site.base}/sitemap_index.xml"
    assert result["sitemaps_processed"] == 2
    by_url = {r["url"]: r for r in result["results"]}
    assert by_url[f"{site.base}/docs/a"]["status"] == "success"
    assert by_url[f"{site.base}/missing"]["status"] == "error"
    page = await MarkdownService.for_url(site.base).get_by_hash(url_hash(f"{site.base}/docs/a"))
    assert "Alpha" in page["content"]


def test_task_parameter_validation():
    spec = TASKS["structured_task"]
    for bad in ({}, {"prompt": "x", "nope": 1}, {"prompt": 3}):
        try:
            spec.validate(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")
    assert spec.validate({"prompt": "x"}) == {"prompt": "x"}


@pytest.mark.parametrize("site", ["pages", "index", "malformed"], indirect=True)
async def test_fallback_sitemap_is_downloaded_once(site):
    result = await SitemapCrawler(site.base).crawl()
    assert site.hits["/sitemap.xml"] == 1
    assert result["sitemap_url"] == f"{site.base}/sitemap.xml"
    if site.param_mode == "malformed":
        assert result["pages_processed"] == 0
        assert result["results"][0]["type"] == "sitemap"
        assert result["results"][0]["status"] == "error"
    else:
        assert result["pages_processed"] == 3
        assert result["sitemaps_processed"] == (2 if site.param_mode == "index" else 1)
        by_url = {r["url"]: r for r in result["results"]}
        assert by_url[f"{site.base}/docs/a"]["status"] == "success"
        assert by_url[f"{site.base}/missing"]["status"] == "error"


async def test_sitemap_crawl_reads_gzipped_sitemaps():
    async def robots(request: web.Request) -> web.Response:
        return web.Response(text=f"User-agent: *\nSitemap: {base}/sitemap_index.xml.gz\n")

    async def sitemap_index_gz(request: web.Request) -> web.Response:
        xml = (
            '<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<sitemap><loc>{base}/sitemap_pages.xml.gz</loc></sitemap></sitemapindex>"
        )
        return web.Response(
            body=gzip.compress(xml.encode("utf-8")), content_type="application/x-gzip"
        )

    async def sitemap_pages_gz(request: web.Request) -> web.Response:
        xml = (
            '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{base}/gz-page</loc></url></urlset>"
        )
        return web.Response(
            body=gzip.compress(xml.encode("utf-8")), content_type="application/octet-stream"
        )

    async def page(request: web.Request) -> web.Response:
        return web.Response(text="<html><body><h1>Gzipped OK</h1></body></html>")

    app = web.Application()
    app.router.add_get("/robots.txt", robots)
    app.router.add_get("/sitemap_index.xml.gz", sitemap_index_gz)
    app.router.add_get("/sitemap_pages.xml.gz", sitemap_pages_gz)
    app.router.add_get("/gz-page", page)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")
    try:
        result = await SitemapCrawler(base).crawl()
        assert result["sitemaps_processed"] == 2
        assert result["pages_processed"] == 1
        assert result["results"][0]["url"] == f"{base}/gz-page"
        assert result["results"][0]["status"] == "success"
    finally:
        await server.close()


def test_recursive_crawler_is_in_scope_respects_path_segments():
    crawler = RecursiveCrawler("https://ex.com/docs")
    assert crawler.is_in_scope("https://ex.com/docs")
    assert crawler.is_in_scope("https://ex.com/docs/")
    assert crawler.is_in_scope("https://ex.com/docs/a")
    assert not crawler.is_in_scope("https://ex.com/docs-old/x")
    assert not crawler.is_in_scope("https://ex.com/documentation")
    assert not crawler.is_in_scope("https://other.com/docs/a")

    trailing = RecursiveCrawler("https://ex.com/docs/")
    assert trailing.is_in_scope("https://ex.com/docs/")
    assert trailing.is_in_scope("https://ex.com/docs/a")
    assert not trailing.is_in_scope("https://ex.com/docs-old/x")

    index_page = RecursiveCrawler("https://ex.com/docs/index.html")
    assert index_page.is_in_scope("https://ex.com/docs/guide")
    assert not index_page.is_in_scope("https://ex.com/docs-old/x")

    version_dir = RecursiveCrawler("https://ex.com/v1.0")
    assert version_dir.is_in_scope("https://ex.com/v1.0/guide")
    assert not version_dir.is_in_scope("https://ex.com/v1.0-beta/guide")

    backward = RecursiveCrawler("https://ex.com/docs", allowed_backward_links=True)
    assert backward.is_in_scope("https://ex.com/docs-old/x")
    assert backward.is_in_scope("https://ex.com/")
    assert not backward.is_in_scope("https://other.com/docs")


async def test_sitemap_crawl_uses_all_robots_sitemaps():
    async def robots(request: web.Request) -> web.Response:
        return web.Response(
            text=(
                "User-agent: *\n"
                f"Sitemap: {base}/sitemap-a.xml\n"
                f"SITEMAP: {base}/sitemap-b.xml\n"
                f"sitemap: {base}/sitemap-a.xml\n"
            )
        )

    async def sitemap_a(request: web.Request) -> web.Response:
        body = (
            '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{base}/a</loc></url></urlset>"
        )
        return web.Response(text=body, content_type="application/xml")

    async def sitemap_b(request: web.Request) -> web.Response:
        body = (
            '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{base}/b</loc></url></urlset>"
        )
        return web.Response(text=body, content_type="application/xml")

    async def page(request: web.Request) -> web.Response:
        return web.Response(text=f"<html><body><h1>{request.path}</h1></body></html>")

    app = web.Application()
    app.router.add_get("/robots.txt", robots)
    app.router.add_get("/sitemap-a.xml", sitemap_a)
    app.router.add_get("/sitemap-b.xml", sitemap_b)
    app.router.add_get("/a", page)
    app.router.add_get("/b", page)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")
    try:
        result = await SitemapCrawler(base).crawl()
        assert result["sitemap_url"] == f"{base}/sitemap-a.xml"
        assert result["sitemap_urls"] == [f"{base}/sitemap-a.xml", f"{base}/sitemap-b.xml"]
        assert result["sitemaps_processed"] == 2
        urls = {r["url"] for r in result["results"] if r["status"] == "success"}
        assert urls == {f"{base}/a", f"{base}/b"}
    finally:
        await server.close()


async def test_sitemap_crawl_rejects_gzip_bomb(monkeypatch):
    monkeypatch.setenv("MDCRAWL_MAX_PAGE_BYTES", "1024")
    from mdcrawl.config import get_settings

    get_settings.cache_clear()

    async def robots(request: web.Request) -> web.Response:
        return web.Response(text=f"User-agent: *\nSitemap: {base}/bomb.xml.gz\n")

    async def bomb(request: web.Request) -> web.Response:
        payload = gzip.compress(b"A" * 50_000)
        assert len(payload) < 1024
        return web.Response(body=payload, content_type="application/x-gzip")

    app = web.Application()
    app.router.add_get("/robots.txt", robots)
    app.router.add_get("/bomb.xml.gz", bomb)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")
    try:
        result = await SitemapCrawler(base).crawl()
        assert result["pages_processed"] == 0
        assert len(result["results"]) == 1
        assert result["results"][0]["type"] == "sitemap"
        assert result["results"][0]["status"] == "error"
        assert "larger than" in result["results"][0]["error"]
    finally:
        await server.close()
