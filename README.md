# mdcrawl

[![CI](https://github.com/Skelf-Research/mdcrawl/actions/workflows/ci.yml/badge.svg)](https://github.com/Skelf-Research/mdcrawl/actions/workflows/ci.yml) [![License](https://img.shields.io/github/license/Skelf-Research/mdcrawl)](LICENSE)

mdcrawl is a small self-hosted service that turns web pages into clean Markdown
you can feed to an LLM. You give it a URL; it fetches the page, strips scripts
and styling, converts the rest to Markdown and caches the result. It can also
crawl a whole site (by sitemap or by following links) in the background, and
optionally ask an OpenAI-compatible model to pull structured JSON out of a page.

It is a FastAPI app with a SQLite cache and an optional Redis-backed worker.
There are no accounts, no billing and nothing phones home.

A Python client lives at [Skelf-Research/mdcrawl-python](https://github.com/Skelf-Research/mdcrawl-python).

## Quick start

### With Docker Compose

```bash
git clone https://github.com/Skelf-Research/mdcrawl.git
cd mdcrawl
docker compose up -d --build
curl -s 'http://localhost:8000/api/v1/url/md?url=https://docs.python.org/3/tutorial/appetite.html' | jq -r .content
```

This starts the API on `127.0.0.1:8000`, a background worker and Redis. Set
`MDCRAWL_PORT` to use another host port. Cached pages are kept in the
`mdcrawl-data` volume.

### With uv

You need Python 3.10+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Skelf-Research/mdcrawl.git
cd mdcrawl
uv run mdcrawl convert https://example.com   # one page to stdout, no server
uv run mdcrawl convert page.html             # saved HTML, no network
cat page.html | uv run mdcrawl convert -      # HTML from stdin
uv run mdcrawl serve                         # API on http://127.0.0.1:8000
```

`serve` alone handles the `/url` and `/hash` endpoints. Background tasks need
Redis and a worker:

```bash
docker run -d -p 6379:6379 redis:7-alpine    # or any Redis you have
uv run mdcrawl worker
```

Interactive API docs are at `http://127.0.0.1:8000/docs`.

## API

All endpoints are under `/api/v1`. If `MDCRAWL_API_KEYS` is set, every endpoint
except `/health` needs `Authorization: Bearer <key>`.

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/health` | Liveness check. |
| GET | `/url/services` | Lists the page services: `md` (Markdown) and `raw` (HTML). |
| GET | `/url/{service}?url=...&refresh=false` | Fetches (or reads from cache) one page. |
| GET | `/url/{service}/{url}` | Same, with the target URL in the path. |
| GET | `/hash/{service}/{domain}/{url_hash}` | Reads a cached page by its hash. |
| GET | `/task/services` | Lists background tasks and their parameters. |
| POST | `/task/{service}` | Queues a task. Body: `{"url": "...", "parameters": {...}}`. |
| GET | `/task/{service}/{task_id}` | Task status, and the result once it is `complete`. |

Page responses look like this:

```json
{"service": "md", "url": "https://example.com", "url_hash": "c984d06a...", "content": "..."}
```

`url_hash` is the MD5 of the URL with lowercased scheme and host (path and query keep their case, fragment is dropped). It is the key used by `/hash`.

### Background tasks

| Task | Parameters | Result |
| --- | --- | --- |
| `sitemap_crawl` | `max_pages` (1000), `concurrent_requests` (5), `refresh` | Finds every sitemap listed in `robots.txt` (or falls back to `/sitemap.xml`, fetched once), follows sitemap indexes, and converts every page. |
| `recursive_crawl` | `max_pages` (100), `concurrent_requests` (5), `allowed_backward_links` (false), `refresh` | Breadth-first crawl of links on the same host. By default only paths under the start URL's path. |
| `structured_task` | `prompt` (required), `json_schema`, `refresh` | Converts the page to Markdown and asks the model for JSON. Needs `OPENAI_API_KEY`. |

Crawl results list each page with its `url_hash`. The Markdown itself is in the
cache, so read it with `/hash/md/{domain}/{url_hash}`.

```bash
curl -s -X POST http://localhost:8000/api/v1/task/recursive_crawl \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://docs.python.org/3/tutorial/", "parameters": {"max_pages": 5}}'
# {"task_id": "7ba5...", "status": "queued", "status_url": "/api/v1/task/recursive_crawl/7ba5..."}

curl -s http://localhost:8000/api/v1/task/recursive_crawl/7ba5...
```

Task status is one of `queued`, `deferred`, `in_progress`, `complete`, `failed`
or `not_found`. Results are kept in Redis for `MDCRAWL_TASK_RESULT_TTL` seconds.

## Configuration

Settings come from environment variables or a `.env` file in the working
directory. See [`.env.example`](.env.example). Numeric runtime settings must be
positive whole numbers. `serve` and `worker` reject invalid values at startup and
name the variable to fix.

| Variable | Default | Meaning |
| --- | --- | --- |
| `MDCRAWL_DATA_DIR` | `./data` (`/data` in Docker) | Directory for the SQLite cache files. |
| `MDCRAWL_API_KEYS` | empty | Comma-separated bearer tokens. Empty means no auth. |
| `MDCRAWL_REDIS_URL` | `redis://localhost:6379/0` | Redis used by tasks. |
| `MDCRAWL_USER_AGENT` | `mdcrawl/<version> (+repo URL)` | User-Agent sent when fetching. |
| `MDCRAWL_FETCH_TIMEOUT` | `20` | Seconds per page fetch. |
| `MDCRAWL_MAX_PAGE_BYTES` | `10485760` | Pages larger than this are rejected. |
| `MDCRAWL_WORKER_CONCURRENCY` | `4` | Tasks a worker runs at once. |
| `MDCRAWL_TASK_RESULT_TTL` | `86400` | Seconds task results are kept. |
| `MDCRAWL_CACHE_TTL` | `0` | Seconds before a cached page is fetched again. `0` means cached pages never expire. |
| `OPENAI_API_KEY` | empty | For `structured_task`. |
| `OPENAI_BASE_URL` | OpenAI | Point at any OpenAI-compatible API (for example a local Ollama). |
| `MDCRAWL_OPENAI_MODEL` | `gpt-4o-mini` | Model for `structured_task`. |
| `MDCRAWL_LLM_MAX_CHARS` | `100000` | Markdown is cut to this length before it is sent to the model. |
| `MDCRAWL_PORT` | `8000` | Host port in `docker-compose.yml`. |

## How it works

- `fetch.py` downloads a page with aiohttp (timeout and size limit applied) and
  converts HTML to Markdown with BeautifulSoup and
  [markdownify](https://github.com/matthewwithanm/python-markdownify), after
  removing `script`, `style`, `noscript`, `template`, `svg` and `iframe`. If
  the page has a `<main>` element (or `role="main"`, or exactly one
  `<article>`), only that part is converted, which drops most navigation.
  It decodes the page with the charset in the `Content-Type` header. If the
  header names none, it uses the byte order mark, `<meta charset>` or XML
  declaration of the document, and UTF-8 if there is none of these or the
  declared charset cannot be right.
- `services.py` has the `raw` and `md` services. Each caches its output per
  domain in `MDCRAWL_DATA_DIR/<domain>_<service>.db` (SQLite, Brotli-compressed).
  A cached page is returned until you pass `refresh=true` or, if
  `MDCRAWL_CACHE_TTL` is set, until it reaches that age.
- `tasks.py` holds the crawlers and the structured extraction. They run in an
  [arq](https://github.com/python-arq/arq) worker and write every page into the
  same cache.
- `app.py` is the FastAPI app.

## Security notes

mdcrawl fetches whatever URL it is given, from wherever it runs. That includes
addresses on your private network. Keep it bound to localhost (the default) or
set `MDCRAWL_API_KEYS` before exposing it, and do not run it where it can reach
things that should stay private. See [SECURITY.md](SECURITY.md).

## Development

```bash
uv run pytest                 # tests; the Redis end-to-end test is skipped
MDCRAWL_TEST_REDIS_URL=redis://localhost:6379/0 uv run pytest   # include it
uv run ruff check . && uv run ruff format --check .
```

## Contributing

Issues and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md)
first. Issues labelled `good first issue` are a good place to start.

## License

MIT. See [LICENSE](LICENSE).
