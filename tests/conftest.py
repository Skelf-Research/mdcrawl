import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from mdcrawl.config import get_settings

PAGES = {
    "/": "<html><head><title>Home</title><script>var x = 1;</script></head><body>"
    "<h1>Home</h1><p>Welcome to the <b>test</b> site.</p>"
    '<a href="/docs/">Docs</a> <a href="/other">Other</a> '
    '<a href="https://elsewhere.example/">External</a></body></html>',
    "/docs/": "<html><body><h1>Docs</h1><ul><li>One</li><li>Two</li></ul>"
    '<a href="/docs/a">A</a> <a href="b#section">B</a> <a href="/">Up</a></body></html>',
    "/docs/a": "<html><body><h2>Page A</h2><p>Alpha</p></body></html>",
    "/docs/b": "<html><body><h2>Page B</h2><p>Bravo</p></body></html>",
    "/other": "<html><body><p>Other page</p></body></html>",
}


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Point every test at an empty data dir and default settings."""
    for var in ("MDCRAWL_API_KEYS", "MDCRAWL_REDIS_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MDCRAWL_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
async def site(request):
    """A small local website with pages, robots.txt and a nested sitemap."""
    sitemap_mode = getattr(request, "param", "advertised")
    hits: dict[str, int] = {}

    async def page(request: web.Request) -> web.Response:
        hits[request.path] = hits.get(request.path, 0) + 1
        if request.path not in PAGES:
            raise web.HTTPNotFound()
        return web.Response(text=PAGES[request.path], content_type="text/html")

    async def robots(request: web.Request) -> web.Response:
        robots_override = getattr(server, "robots_override", None)
        if robots_override is not None:
            status, rules = robots_override
            return web.Response(status=status, text=rules)
        if sitemap_mode != "advertised":
            return web.Response(text="User-agent: *\n")
        return web.Response(text=f"User-agent: *\nSitemap: {base}/sitemap_index.xml\n")

    async def sitemap_index(request: web.Request) -> web.Response:
        body = (
            '<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<sitemap><loc>{base}/sitemap_pages.xml</loc></sitemap></sitemapindex>"
        )
        return web.Response(text=body, content_type="application/xml")

    async def sitemap_pages(request: web.Request) -> web.Response:
        locs = "".join(f"<url><loc>{base}{p}</loc></url>" for p in ("/", "/docs/a", "/missing"))
        body = (
            '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"{locs}</urlset>"
        )
        return web.Response(text=body, content_type="application/xml")

    async def fallback_sitemap(request: web.Request) -> web.Response:
        hits[request.path] = hits.get(request.path, 0) + 1
        if sitemap_mode == "index":
            return await sitemap_index(request)
        if sitemap_mode == "malformed":
            return web.Response(text="", content_type="application/xml")
        return await sitemap_pages(request)

    app = web.Application()
    app.router.add_get("/robots.txt", robots)
    app.router.add_get("/sitemap.xml", fallback_sitemap)
    app.router.add_get("/sitemap_index.xml", sitemap_index)
    app.router.add_get("/sitemap_pages.xml", sitemap_pages)
    app.router.add_get("/{tail:.*}", page)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")
    server.param_mode = sitemap_mode
    server.hits = hits
    server.base = base
    yield server
    await server.close()
