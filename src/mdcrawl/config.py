"""Runtime configuration, read from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache

from dotenv import load_dotenv

from . import __version__

DEFAULT_USER_AGENT = f"mdcrawl/{__version__} (+https://github.com/Skelf-Research/mdcrawl)"


def _int(name: str, default: int, minimum: int = 1) -> int:
    value = os.getenv(name)
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a whole number, got {value!r}") from exc
    if number < minimum:
        requirement = "greater than zero" if minimum == 1 else f"at least {minimum}"
        raise ValueError(f"{name} must be {requirement}, got {value!r}")
    return number


@dataclass(frozen=True)
class Settings:
    data_dir: str = "./data"
    api_keys: tuple[str, ...] = field(default_factory=tuple)
    redis_url: str = "redis://localhost:6379/0"
    user_agent: str = DEFAULT_USER_AGENT
    fetch_timeout: int = 20
    max_page_bytes: int = 10 * 1024 * 1024
    worker_concurrency: int = 4
    task_result_ttl: int = 86400
    cache_ttl: int = 0
    openai_model: str = "gpt-4o-mini"
    llm_max_chars: int = 100_000

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv()
        keys = tuple(k.strip() for k in os.getenv("MDCRAWL_API_KEYS", "").split(",") if k.strip())
        return cls(
            data_dir=os.getenv("MDCRAWL_DATA_DIR", cls.data_dir),
            api_keys=keys,
            redis_url=os.getenv("MDCRAWL_REDIS_URL", cls.redis_url),
            user_agent=os.getenv("MDCRAWL_USER_AGENT", DEFAULT_USER_AGENT),
            fetch_timeout=_int("MDCRAWL_FETCH_TIMEOUT", cls.fetch_timeout),
            max_page_bytes=_int("MDCRAWL_MAX_PAGE_BYTES", cls.max_page_bytes),
            worker_concurrency=_int("MDCRAWL_WORKER_CONCURRENCY", cls.worker_concurrency),
            task_result_ttl=_int("MDCRAWL_TASK_RESULT_TTL", cls.task_result_ttl),
            cache_ttl=_int("MDCRAWL_CACHE_TTL", cls.cache_ttl, minimum=0),
            openai_model=os.getenv("MDCRAWL_OPENAI_MODEL", cls.openai_model),
            llm_max_chars=_int("MDCRAWL_LLM_MAX_CHARS", cls.llm_max_chars),
        )


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()
