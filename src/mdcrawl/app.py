"""HTTP API (FastAPI)."""

from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from typing import Any

from arq import ArqRedis, create_pool
from arq.connections import RedisSettings
from arq.jobs import Job, JobStatus
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from . import __version__, fetch, services, tasks
from .config import get_settings
from .storage import PageStore, PageStoreConfig

bearer = HTTPBearer(auto_error=False)


def require_api_key(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> None:
    """Check the bearer token if MDCRAWL_API_KEYS is set; allow everything otherwise."""
    keys = get_settings().api_keys
    if not keys:
        return
    token = credentials.credentials if credentials else ""
    if not any(secrets.compare_digest(token.encode(), key.encode()) for key in keys):
        raise HTTPException(status_code=401, detail="Missing or invalid API key")


class TaskRequest(BaseModel):
    url: str
    parameters: dict[str, Any] = Field(default_factory=dict)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = None
    yield
    if app.state.redis is not None:
        await app.state.redis.aclose()


async def get_redis(request: Request) -> ArqRedis:
    app = request.app
    if app.state.redis is None:
        try:
            app.state.redis = await create_pool(
                RedisSettings.from_dsn(get_settings().redis_url),
                default_queue_name=tasks.QUEUE_NAME,
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=503,
                detail=f"Task queue unavailable (is Redis running at MDCRAWL_REDIS_URL?): {exc}",
            ) from exc
    return app.state.redis


api = APIRouter(prefix="/api/v1")
protected = APIRouter(dependencies=[Depends(require_api_key)])


@api.get("/health")
async def health() -> dict:
    return {"status": "healthy", "version": __version__}


@protected.get("/url/services")
async def url_services() -> list[dict]:
    return services.list_services()


async def _process(service: str, url: str, refresh: bool) -> dict:
    try:
        service_cls = services.get_service(service)
        instance = service_cls.for_url(url)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc.args[0])) from exc
    try:
        content = await instance.process_url(url, refresh=refresh)
    except fetch.FetchError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return services.describe(service, url, content)


@protected.get("/url/{service}")
async def process_url_query(
    service: str,
    url: str = Query(..., description="Absolute http(s) URL to process"),
    refresh: bool = Query(False, description="Ignore the cache and fetch again"),
) -> dict:
    """Process a URL given as the ``url`` query parameter (recommended form)."""
    return await _process(service, url, refresh)


@protected.get("/url/{service}/{url:path}")
async def process_url_path(service: str, url: str, request: Request) -> dict:
    """Process a URL given in the path. Any query string is treated as part of the target URL."""
    if request.url.query:
        url = f"{url}?{request.url.query}"
    return await _process(service, url, refresh=False)


@protected.get("/hash/{service}/{domain}/{page_hash}")
async def get_by_hash(service: str, domain: str, page_hash: str) -> dict:
    """Read a cached page by domain and URL hash (scheme and host lowercased, fragment dropped)."""
    try:
        service_cls = services.get_service(service)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc.args[0])) from exc
    page = await service_cls(domain).get_by_hash(page_hash)
    if page is None:
        raise HTTPException(status_code=404, detail="Content not found")
    return {
        **services.describe(service, page["url"], page["content"]),
        "updated_at": page["updated_at"],
    }


@protected.get("/pages/{service}/{domain}")
async def list_pages(
    service: str,
    domain: str,
    page: int = Query(1, ge=1, description="Page number, starting at 1"),
    per_page: int = Query(50, ge=1, le=100, description="Number of cached pages to return"),
) -> dict:
    """List cached pages for a domain without creating a cache file."""
    try:
        service_cls = services.get_service(service)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc.args[0])) from exc
    store = PageStore(
        f"{domain}_{service_cls.name}", PageStoreConfig(db_path=get_settings().data_dir)
    )
    return await store.list_existing(page, per_page)


@protected.get("/task/services")
async def task_services() -> list[dict]:
    return tasks.list_tasks()


@protected.post("/task/{service}")
async def create_task(service: str, body: TaskRequest, request: Request) -> dict:
    spec = tasks.TASKS.get(service)
    if spec is None:
        raise HTTPException(status_code=400, detail=f"Unknown task service {service!r}")
    try:
        fetch.validate_url(body.url)
        params = spec.validate(dict(body.parameters))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    redis = await get_redis(request)
    job = await redis.enqueue_job(spec.name, body.url, **params)
    if job is None:  # pragma: no cover - only happens with a duplicate job id
        raise HTTPException(status_code=409, detail="Task already exists")
    return {
        "task_id": job.job_id,
        "service": service,
        "status": "queued",
        "status_url": f"/api/v1/task/{service}/{job.job_id}",
    }


@protected.get("/task/{service}/{task_id}")
async def task_status(service: str, task_id: str, request: Request) -> JSONResponse:
    redis = await get_redis(request)
    job = Job(task_id, redis, _queue_name=tasks.QUEUE_NAME)
    status = await job.status()
    body: dict[str, Any] = {"task_id": task_id, "service": service}
    if status == JobStatus.not_found:
        return JSONResponse({**body, "status": "not_found"}, status_code=404)
    if status != JobStatus.complete:
        return JSONResponse({**body, "status": status.value})
    info = await job.result_info()
    if info is None or info.function != service:
        return JSONResponse({**body, "status": "not_found"}, status_code=404)
    body["input"] = {"url": info.args[0] if info.args else None, "parameters": info.kwargs}
    if info.success:
        body.update(status="complete", result=info.result)
    else:
        body.update(status="failed", error=str(info.result))
    return JSONResponse(body)


api.include_router(protected)


def create_app() -> FastAPI:
    app = FastAPI(
        title="mdcrawl",
        version=__version__,
        description="Turn web pages into clean Markdown for LLMs.",
        lifespan=lifespan,
    )
    app.include_router(api)
    return app


app = create_app()
