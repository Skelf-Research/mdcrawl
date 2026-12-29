"""SQLite page cache with Brotli-compressed content.

Each store is one SQLite file under the data directory, named
``<domain>_<service>.db``. Pages are keyed by the MD5 of the URL with lowercased scheme and host.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import aiosqlite
import brotli


def url_hash(url: str) -> str:
    """Return the cache key for a URL: MD5 of the URL with lowercased scheme and host."""
    p = urlsplit(url)
    key = urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path, p.query, ""))
    return hashlib.md5(key.encode()).hexdigest()


def safe_store_name(name: str) -> str:
    """Make a store name safe to use as a file name."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".")
    return cleaned or "_"


@dataclass
class PageStoreConfig:
    db_path: str
    compression_level: int = 11


class PageStore:
    """Async page cache backed by one SQLite file."""

    def __init__(self, store_name: str, config: PageStoreConfig):
        self.store_name = safe_store_name(store_name)
        self.config = config
        self.db_path = os.path.join(config.db_path, f"{self.store_name}.db")
        self._initialized = False

    @classmethod
    async def create(cls, store_name: str, config: PageStoreConfig) -> PageStore:
        store = cls(store_name, config)
        await store._init_db()
        return store

    async def _init_db(self) -> None:
        if self._initialized:
            return
        os.makedirs(self.config.db_path, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT UNIQUE NOT NULL,
                    url_hash TEXT UNIQUE NOT NULL,
                    content BLOB,
                    content_hash TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_updated_at ON pages(updated_at)")
            await conn.commit()
        self._initialized = True

    def _compress(self, content: str) -> bytes:
        return brotli.compress(content.encode("utf-8"), quality=self.config.compression_level)

    @staticmethod
    def _decompress(blob: bytes) -> str:
        return brotli.decompress(blob).decode("utf-8")

    async def create_or_update_page(self, url: str, content: str) -> None:
        """Insert a page, or update it if its content changed."""
        await self._init_db()
        compressed = self._compress(content)
        content_hash = hashlib.md5(compressed).hexdigest()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO pages (url, url_hash, content, content_hash)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(url_hash) DO UPDATE SET
                    content = excluded.content,
                    content_hash = excluded.content_hash,
                    updated_at = CURRENT_TIMESTAMP
                WHERE content_hash != excluded.content_hash
                """,
                (url, url_hash(url), compressed, content_hash),
            )
            await conn.commit()

    async def get_page(self, url: str) -> dict | None:
        return await self.get_page_by_hash(url_hash(url))

    async def get_page_by_hash(self, page_hash: str) -> dict | None:
        await self._init_db()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            cursor = await conn.execute("SELECT * FROM pages WHERE url_hash = ?", (page_hash,))
            row = await cursor.fetchone()
        if row is None:
            return None
        return {
            "url": row["url"],
            "content": self._decompress(row["content"]),
            "updated_at": row["updated_at"],
        }

    async def get_pages(self, page: int = 1, per_page: int = 10) -> list[dict]:
        """Paginated list of cached pages (url and timestamps only), newest first."""
        await self._init_db()
        offset = (page - 1) * per_page
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            cursor = await conn.execute(
                "SELECT id, url, url_hash, updated_at FROM pages "
                "ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (per_page, offset),
            )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def count_pages(self) -> int:
        await self._init_db()
        async with aiosqlite.connect(self.db_path) as conn:
            cursor = await conn.execute("SELECT COUNT(*) FROM pages")
            row = await cursor.fetchone()
        return row[0] if row else 0

    async def delete_page(self, url: str) -> bool:
        await self._init_db()
        async with aiosqlite.connect(self.db_path) as conn:
            cursor = await conn.execute("DELETE FROM pages WHERE url_hash = ?", (url_hash(url),))
            await conn.commit()
            return cursor.rowcount > 0

    async def list_existing(self, page: int, per_page: int) -> dict:
        """List pages from an existing cache without creating a file or directory."""
        if not await asyncio.to_thread(os.path.isfile, self.db_path):
            return {"total": 0, "pages": []}
        uri = Path(self.db_path).absolute().as_uri() + "?mode=ro"
        try:
            async with aiosqlite.connect(uri, uri=True) as conn:
                conn.row_factory = aiosqlite.Row
                await conn.execute("BEGIN")
                cursor = await conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'pages'"
                )
                if await cursor.fetchone() is None:
                    return {"total": 0, "pages": []}
                cursor = await conn.execute("SELECT COUNT(*) FROM pages")
                row = await cursor.fetchone()
                total = row[0] if row else 0
                offset = (page - 1) * per_page
                if offset >= total:
                    return {"total": total, "pages": []}
                cursor = await conn.execute(
                    "SELECT url, url_hash, updated_at FROM pages "
                    "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
                    (per_page, offset),
                )
                rows = await cursor.fetchall()
                return {"total": total, "pages": [dict(r) for r in rows]}
        except aiosqlite.OperationalError:
            # The cache file may have been removed between the check and opening it.
            if not os.path.isfile(self.db_path):
                return {"total": 0, "pages": []}
            raise
