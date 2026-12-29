from pathlib import Path

import httpx
import pytest

from mdcrawl.app import create_app
from mdcrawl.config import get_settings
from mdcrawl.storage import PageStore, PageStoreConfig, url_hash


@pytest.fixture
async def client():
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def test_list_cached_pages(client):
    data = get_settings().data_dir
    store = await PageStore.create("example.com:8080_md", PageStoreConfig(db_path=data))
    urls = [f"http://example.com:8080/{part}" for part in ("a", "b", "日本語")]
    for url in urls:
        await store.create_or_update_page(url, "content")

    r = await client.get("/api/v1/pages/md/example.com:8080")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 3
    assert {p["url"] for p in body["pages"]} == set(urls)
    for p in body["pages"]:
        assert set(p) == {"url", "url_hash", "updated_at"}
        assert p["url_hash"] == url_hash(p["url"])

    first = (await client.get("/api/v1/pages/md/example.com:8080?page=1&per_page=2")).json()
    second = (await client.get("/api/v1/pages/md/example.com:8080?page=2&per_page=2")).json()
    assert len(first["pages"]) == 2 and len(second["pages"]) == 1
    assert first["pages"] + second["pages"] == body["pages"]
    assert first["total"] == second["total"] == 3

    end = await client.get("/api/v1/pages/md/example.com:8080?page=999999999999999999999")
    assert end.status_code == 200 and end.json() == {"total": 3, "pages": []}

    other = await client.get("/api/v1/pages/raw/example.com:8080")
    assert other.json() == {"total": 0, "pages": []}


async def test_list_unknown_domain_does_not_create_cache(client):
    data = Path(get_settings().data_dir)
    assert not data.exists()
    r = await client.get("/api/v1/pages/md/unknown.example")
    assert r.status_code == 200
    assert r.json() == {"total": 0, "pages": []}
    assert not data.exists()

    await PageStore.create("known.example_md", PageStoreConfig(db_path=str(data)))
    r = await client.get("/api/v1/pages/md/unknown.example")
    assert r.status_code == 200 and r.json() == {"total": 0, "pages": []}
    assert sorted(p.name for p in data.iterdir()) == ["known.example_md.db"]


async def test_list_special_data_directory(tmp_path, monkeypatch):
    data = tmp_path / "data #?%"
    monkeypatch.setenv("MDCRAWL_DATA_DIR", str(data))
    get_settings.cache_clear()
    store = await PageStore.create("example.com_md", PageStoreConfig(db_path=str(data)))
    await store.create_or_update_page("https://example.com/", "content")
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/v1/pages/md/example.com")
    assert r.status_code == 200 and r.json()["total"] == 1


async def test_list_pages_validation_and_auth(client, monkeypatch):
    assert (await client.get("/api/v1/pages/pdf/example.com")).status_code == 400
    for query in ("page=0", "page=-1", "per_page=0", "per_page=101", "page=x"):
        r = await client.get(f"/api/v1/pages/md/example.com?{query}")
        assert r.status_code == 422, query
    monkeypatch.setenv("MDCRAWL_API_KEYS", "secret")
    get_settings.cache_clear()
    assert (await client.get("/api/v1/pages/md/example.com")).status_code == 401
    r = await client.get("/api/v1/pages/md/example.com", headers={"Authorization": "Bearer secret"})
    assert r.status_code == 200
