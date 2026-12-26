"""Tests for the MCP server tools and URL safety checks."""

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

pytest.importorskip("mcp")

from mcp import Client  # noqa: E402

from mdcrawl.config import Settings, get_settings  # noqa: E402
from mdcrawl.fetch import fetch_text  # noqa: E402
from mdcrawl.mcp import create_server, ensure_public_url  # noqa: E402


async def allow_all(url: str) -> None:
    return None


def text_of(result) -> str:
    return "\n".join(getattr(item, "text", "") for item in result.content)


class FakeClient:
    def __init__(self):
        self.calls = []

    async def markdown(self, url):
        self.calls.append(("markdown", url))
        return {"content": "# Remote\n"}

    async def get_by_hash(self, page_hash):
        self.calls.append(("get_by_hash", page_hash))
        return {"content": "# Cached\n"}

    async def run_task(self, service, url, parameters):
        self.calls.append((service, url, parameters))
        if service == "structured_extraction":
            return {"result": {"title": "Home"}}
        return {
            "results": [
                {
                    "url": "https://example.com/",
                    "url_hash": "a" * 32,
                    "title": "Home",
                }
            ]
        }


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost:8000/",
        "https://user:secret@example.com/",
        "file:///etc/passwd",
    ],
)
async def test_private_and_unsafe_urls_are_refused(url):
    with pytest.raises(ValueError):
        await ensure_public_url(url)


async def test_hostname_resolving_to_private_address_is_refused():
    async def resolver(host, port):
        return ["93.184.216.34", "127.0.0.1"]

    with pytest.raises(ValueError, match="non public"):
        await ensure_public_url("https://example.com/", resolver=resolver)


async def test_public_hostname_is_allowed():
    async def resolver(host, port):
        return ["93.184.216.34"]

    await ensure_public_url("https://example.com/", resolver=resolver)


async def test_fetch_markdown_in_process(site):
    base, _hits = site
    server = create_server(
        settings=Settings(data_dir=get_settings().data_dir),
        url_validator=allow_all,
    )
    async with Client(server) as client:
        result = await client.call_tool("fetch_markdown", {"url": base + "/"})
        assert not result.is_error
        assert "# Home" in text_of(result)
        assert "Welcome to the" in text_of(result)

        truncated = await client.call_tool(
            "fetch_markdown", {"url": base + "/", "max_chars": 20}
        )
        assert len(text_of(truncated)) <= 20
        assert text_of(truncated).endswith("[truncated]")


async def test_fetch_markdown_refuses_private_url_by_default():
    server = create_server(settings=Settings(data_dir=get_settings().data_dir))
    async with Client(server) as client:
        result = await client.call_tool(
            "fetch_markdown", {"url": "http://127.0.0.1:8000/"}
        )
        assert result.is_error
        assert "non public" in text_of(result)


async def test_tools_are_listed():
    server = create_server(settings=Settings(), url_validator=allow_all)
    async with Client(server) as client:
        listed = await client.list_tools()
        names = {tool.name for tool in listed.tools}
        assert names == {"fetch_markdown", "crawl_site", "read_cached", "extract"}


async def test_crawl_requires_a_server():
    server = create_server(settings=Settings(), url_validator=allow_all)
    async with Client(server) as client:
        result = await client.call_tool(
            "crawl_site", {"url": "https://example.com/"}
        )
        assert result.is_error
        assert "MDCRAWL_URL" in text_of(result)


async def test_remote_tools_and_page_cap():
    fake = FakeClient()
    server = create_server(
        settings=Settings(mcp_max_pages=2),
        url_validator=allow_all,
        client=fake,
    )
    async with Client(server) as client:
        crawl = await client.call_tool(
            "crawl_site",
            {
                "url": "https://example.com/",
                "max_pages": 99,
                "strategy": "recursive",
            },
        )
        assert not crawl.is_error
        assert "a" * 32 in text_of(crawl)
        assert fake.calls[-1] == (
            "recursive_crawl",
            "https://example.com/",
            {"max_pages": 2},
        )

        cached = await client.call_tool("read_cached", {"hash": "a" * 32})
        assert "# Cached" in text_of(cached)

        extracted = await client.call_tool(
            "extract",
            {
                "url": "https://example.com/",
                "prompt": "Return the title",
                "schema": {"type": "object"},
            },
        )
        assert not extracted.is_error
        assert "Home" in text_of(extracted)
        assert fake.calls[-1][2]["schema"] == {"type": "object"}


async def test_redirect_targets_are_validated():
    hits = []

    async def redirect(request):
        raise web.HTTPFound("/target")

    async def target(request):
        hits.append(request.path)
        return web.Response(text="secret")

    app = web.Application()
    app.router.add_get("/redirect", redirect)
    app.router.add_get("/target", target)
    async with TestServer(app) as server:
        base = str(server.make_url("")).rstrip("/")

        async def validator(url):
            if url.endswith("/target"):
                raise ValueError("Refusing non public URL")

        with pytest.raises(ValueError, match="non public"):
            await fetch_text(base + "/redirect", url_validator=validator)
        assert hits == []
        assert await fetch_text(base + "/redirect") == "secret"
