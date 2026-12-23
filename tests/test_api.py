import os
from urllib.parse import quote

import httpx
import pytest

from mdcrawl.app import create_app
from mdcrawl.config import get_settings


@pytest.fixture
async def client():
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def test_health(client):
    r = await client.get("/api/v1/health")
    assert r.status_code == 200 and r.json()["status"] == "healthy"


async def test_url_md_query_form_and_hash_lookup(client, site):
    r = await client.get("/api/v1/url/md", params={"url": f"{site.base}/docs/a"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert "## Page A" in body["content"]
    domain = site.base.split("://", 1)[1]
    r = await client.get(f"/api/v1/hash/md/{domain}/{body['url_hash']}")
    assert r.status_code == 200 and r.json()["content"] == body["content"]
    r = await client.get(f"/api/v1/hash/md/{domain}/{'0' * 32}")
    assert r.status_code == 404


async def test_hash_lookup_does_not_create_store_files(client):
    data_dir = get_settings().data_dir
    before = set(os.listdir(data_dir)) if os.path.isdir(data_dir) else set()
    for domain in ("unknown.example", "another-host.test:8080", "x" * 50):
        r = await client.get(f"/api/v1/hash/md/{domain}/{'0' * 32}")
        assert r.status_code == 404
    after = set(os.listdir(data_dir)) if os.path.isdir(data_dir) else set()
    assert after == before


async def test_hash_lookup_validates_input(client):
    assert (await client.get(f"/api/v1/hash/md/bad%20domain!/{'0' * 32}")).status_code == 400
    assert (await client.get(f"/api/v1/hash/md/{'a' * 300}/{'0' * 32}")).status_code == 400
    assert (await client.get("/api/v1/hash/md/example.com/not-a-hash")).status_code == 400


async def test_failed_fetch_does_not_create_store_file(client, site):
    r = await client.get("/api/v1/url/md", params={"url": f"{site.base}/missing"})
    assert r.status_code == 502
    data_dir = get_settings().data_dir
    assert not os.path.isdir(data_dir) or os.listdir(data_dir) == []


async def test_url_path_form(client, site):
    r = await client.get(f"/api/v1/url/raw/{site.base}/docs/b")
    assert r.status_code == 200, r.text
    assert "Bravo" in r.json()["content"]


async def test_url_errors(client, site):
    assert (await client.get("/api/v1/url/pdf", params={"url": site.base})).status_code == 400
    assert (await client.get("/api/v1/url/md", params={"url": "notaurl"})).status_code == 400
    r = await client.get("/api/v1/url/md", params={"url": f"{site.base}/missing"})
    assert r.status_code == 502


async def test_services_listing(client):
    assert {s["name"] for s in (await client.get("/api/v1/url/services")).json()} == {"raw", "md"}
    names = {s["name"] for s in (await client.get("/api/v1/task/services")).json()}
    assert names == {"sitemap_crawl", "recursive_crawl", "structured_task"}


async def test_api_key_required_when_configured(client, monkeypatch):
    monkeypatch.setenv("MDCRAWL_API_KEYS", "k1, k2")
    get_settings.cache_clear()
    assert (await client.get("/api/v1/url/services")).status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert (await client.get("/api/v1/url/services", headers=bad)).status_code == 401
    ok = {"Authorization": "Bearer k2"}
    assert (await client.get("/api/v1/url/services", headers=ok)).status_code == 200
    assert (await client.get("/api/v1/health")).status_code == 200


async def test_task_validation_happens_before_queue(client):
    r = await client.post("/api/v1/task/nope", json={"url": "https://example.com"})
    assert r.status_code == 400
    r = await client.post("/api/v1/task/structured_task", json={"url": "https://example.com"})
    assert r.status_code == 400 and "prompt" in r.text


async def test_task_without_redis_returns_503(client, monkeypatch):
    monkeypatch.setenv("MDCRAWL_REDIS_URL", "redis://127.0.0.1:1/0")
    get_settings.cache_clear()
    r = await client.post("/api/v1/task/recursive_crawl", json={"url": "https://example.com"})
    assert r.status_code == 503


REDIS_URL = os.getenv("MDCRAWL_TEST_REDIS_URL")


@pytest.mark.skipif(not REDIS_URL, reason="set MDCRAWL_TEST_REDIS_URL to run against Redis")
async def test_task_end_to_end_with_worker(client, site, monkeypatch):
    from mdcrawl.worker import build_worker

    monkeypatch.setenv("MDCRAWL_REDIS_URL", REDIS_URL)
    get_settings.cache_clear()
    r = await client.post(
        "/api/v1/task/recursive_crawl",
        json={"url": f"{site.base}/docs/", "parameters": {"max_pages": 5}},
    )
    assert r.status_code == 200, r.text
    task = r.json()
    pending = await client.get(task["status_url"])
    assert pending.json()["status"] == "queued"

    worker = build_worker(burst=True, poll_delay=0.1, handle_signals=False)
    try:
        await worker.main()
    finally:
        await worker.close()

    done = (await client.get(task["status_url"])).json()
    assert done["status"] == "complete", done
    assert done["result"]["pages_crawled"] == 3
    assert done["input"]["url"] == f"{site.base}/docs/"
    wrong_service = await client.get(f"/api/v1/task/sitemap_crawl/{task['task_id']}")
    assert wrong_service.status_code == 404
    missing = await client.get(f"/api/v1/task/recursive_crawl/{quote('does-not-exist')}")
    assert missing.status_code == 404
