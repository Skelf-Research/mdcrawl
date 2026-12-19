# Contributing to mdcrawl

Thanks for helping. A few things make reviews quick.

## Setup

```bash
git clone https://github.com/Skelf-Research/mdcrawl.git
cd mdcrawl
uv sync
uv run pytest
```

Tests use a small local web server, so they do not need the internet. The
end-to-end task test needs Redis:

```bash
docker run -d --rm -p 6379:6379 redis:7-alpine
MDCRAWL_TEST_REDIS_URL=redis://localhost:6379/0 uv run pytest
```

## Before you open a pull request

- Run `uv run ruff check .` and `uv run ruff format .`.
- Add or update tests for what you changed.
- Update the README if you change behaviour, the API or a setting.
- Keep pull requests focused on one change.

CI runs lint, tests on Python 3.10, 3.12 and 3.13 (with Redis), and a Docker
build. A maintainer review is required before merge.

## Reporting bugs

Open an issue with the command or request you ran, what you expected and what
happened. For security problems, do not open an issue; see
[SECURITY.md](SECURITY.md).

By contributing you agree that your contributions are licensed under the MIT
License.
