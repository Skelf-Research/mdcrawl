import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from mdcrawl import fetch
from mdcrawl.services import MarkdownService
from mdcrawl.storage import PageStore, PageStoreConfig, safe_store_name, url_hash


def test_html_to_markdown_drops_scripts_and_keeps_structure():
    md = fetch.html_to_markdown(
        "<html><head><style>p{}</style></head><body><script>alert(1)</script>"
        "<h1>Title</h1><p>Hello <a href='/x'>link</a></p><ul><li>a</li></ul></body></html>"
    )
    assert md.startswith("# Title")
    assert "[link](/x)" in md
    assert "- a" in md
    assert "alert" not in md and "p{}" not in md


def test_html_to_markdown_prefers_main_content():
    md = fetch.html_to_markdown(
        "<body><nav>Menu</nav><main><h2>Real</h2><p>Body</p></main><footer>Foot</footer></body>"
    )
    assert md == "## Real\n\nBody\n"


def test_html_to_markdown_uses_role_main():
    md = fetch.html_to_markdown(
        '<body><nav>Menu</nav><div role="main"><h2>Real</h2><p>Body</p></div>'
        "<footer>Foot</footer></body>"
    )
    assert md == "## Real\n\nBody\n"
    assert "Menu" not in md and "Foot" not in md


def test_html_to_markdown_uses_single_article():
    md = fetch.html_to_markdown(
        "<body><nav>Menu</nav><article><h2>Only</h2><p>Text</p></article>"
        "<footer>Foot</footer></body>"
    )
    assert md == "## Only\n\nText\n"
    assert "Menu" not in md and "Foot" not in md


def test_html_to_markdown_keeps_all_articles_when_multiple():
    md = fetch.html_to_markdown(
        "<body><article><h2>First</h2><p>One</p></article>"
        "<article><h2>Second</h2><p>Two</p></article></body>"
    )
    assert md == "## First\n\nOne\n\n## Second\n\nTwo\n"


def test_html_to_markdown_handles_fragment_without_body():
    assert fetch.html_to_markdown("<p>hi</p>") == "hi\n"


def test_html_to_markdown_drops_non_content_tags():
    md = fetch.html_to_markdown(
        "<body><p>keep</p><svg><text>svgtext</text></svg><iframe>frametext</iframe>"
        "<template><p>tmpltext</p></template><noscript><p>nstext</p></noscript></body>"
    )
    assert md == "keep\n"


def test_html_to_markdown_collapses_blank_lines():
    md = fetch.html_to_markdown(
        "<body><h1>Head</h1>\n\n\n\n<p>A</p>\n\n\n\n\n<p>B</p>\n\n\n</body>"
    )
    assert md == "# Head\n\nA\n\nB\n"
    assert "\n\n\n" not in md
    assert md.endswith("\n") and not md.endswith("\n\n")


@pytest.mark.parametrize("bad", ["ftp://example.com", "example.com", "/relative", ""])
def test_validate_url_rejects_non_http(bad):
    with pytest.raises(ValueError):
        fetch.validate_url(bad)


async def test_fetch_errors_on_404(site):
    with pytest.raises(fetch.FetchError):
        await fetch.fetch_text(f"{site.base}/nope")


def _html(charset: str) -> str:
    return f'<html><head><meta charset="{charset}"></head><body>Café crème</body></html>'


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (_html("iso-8859-1").encode("latin-1"), "text/html"),
        (_html("utf-8").encode(), "text/html"),
        ("<body>Café crème</body>".encode(), "text/html"),
        (_html("utf-8").encode("utf-8-sig"), "text/html"),
        (_html("no-such-charset").encode(), "text/html"),
        (_html("utf-16").encode(), "text/html"),
        # The header wins over the document.
        (_html("iso-8859-1").encode(), "text/html; charset=utf-8"),
    ],
    ids=["meta", "meta-utf8", "undeclared", "bom", "unknown", "utf16-in-ascii", "header"],
)
async def test_fetch_uses_the_declared_encoding(body, content_type):
    async def page(request):
        return web.Response(body=body, headers={"Content-Type": content_type})

    app = web.Application()
    app.router.add_get("/", page)
    async with TestServer(app, host="127.0.0.1") as server:
        text = await fetch.fetch_text(str(server.make_url("/")))
    assert "Café crème" in text
    assert not text.startswith("\ufeff")


async def test_fetch_enforces_size_limit(site, monkeypatch):
    monkeypatch.setenv("MDCRAWL_MAX_PAGE_BYTES", "10")
    from mdcrawl.config import get_settings

    get_settings.cache_clear()
    with pytest.raises(fetch.FetchError, match="larger than"):
        await fetch.fetch_text(f"{site.base}/")


async def test_page_store_roundtrip(tmp_path):
    store = await PageStore.create("example.com_md", PageStoreConfig(db_path=str(tmp_path)))
    await store.create_or_update_page("https://Example.com/a", "hello")
    assert (await store.get_page("https://example.com/a"))["content"] == "hello"
    by_hash = await store.get_page_by_hash(url_hash("https://example.com/a"))
    assert by_hash["url"] == "https://Example.com/a"
    await store.create_or_update_page("https://Example.com/a", "changed")
    assert (await store.get_page("https://example.com/a"))["content"] == "changed"
    assert await store.count_pages() == 1
    assert await store.delete_page("https://example.com/a")
    assert await store.count_pages() == 0


def test_safe_store_name_blocks_path_tricks():
    assert "/" not in safe_store_name("../../etc/passwd")
    assert not safe_store_name("..").startswith(".")


async def test_markdown_service_caches(site):
    service = MarkdownService.for_url(f"{site.base}/docs/a")
    first = await service.process_url(f"{site.base}/docs/a")
    second = await service.process_url(f"{site.base}/docs/a")
    assert "## Page A" in first and first == second
    assert site.hits["/docs/a"] == 1
    await service.process_url(f"{site.base}/docs/a", refresh=True)
    assert site.hits["/docs/a"] == 2


def test_url_hash_normalises_scheme_and_host_only():
    assert url_hash("https://ex.com/Foo") != url_hash("https://ex.com/foo")
    assert url_hash("https://ex.com/a?id=Ab") != url_hash("https://ex.com/a?id=ab")
    assert url_hash("HTTPS://EX.COM/a") == url_hash("https://ex.com/a")
    assert url_hash("https://ex.com/a#x") == url_hash("https://ex.com/a")
