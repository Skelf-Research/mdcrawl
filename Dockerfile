FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 1000 mdcrawl && mkdir -p /data && chown mdcrawl /data
USER mdcrawl
ENV PATH="/app/.venv/bin:$PATH" MDCRAWL_DATA_DIR=/data
VOLUME ["/data"]
EXPOSE 8000

CMD ["mdcrawl", "serve", "--host", "0.0.0.0", "--port", "8000"]
