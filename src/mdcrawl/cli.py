"""Command line entry point: ``mdcrawl serve | worker | convert``."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from . import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mdcrawl", description=__doc__)
    parser.add_argument("--version", action="version", version=f"mdcrawl {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the HTTP API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true", help="auto-reload on code changes")

    sub.add_parser("worker", help="run the background task worker (needs Redis)")

    convert = sub.add_parser("convert", help="convert a URL, HTML file or stdin to Markdown")
    convert.add_argument("url", help="HTTP(S) URL, local HTML file, or - for stdin")

    args = parser.parse_args(argv)

    if args.command in ("serve", "worker"):
        from .config import get_settings

        try:
            get_settings()
        except ValueError as exc:
            parser.error(str(exc))

    if args.command == "serve":
        import uvicorn

        uvicorn.run("mdcrawl.app:app", host=args.host, port=args.port, reload=args.reload)
    elif args.command == "worker":
        from .worker import run

        run()
    elif args.command == "convert":
        from .fetch import FetchError, fetch_text, html_to_markdown

        try:
            if args.url == "-":
                html = sys.stdin.read()
            elif (
                not args.url.lower().startswith(("http://", "https://"))
                and Path(args.url).is_file()
            ):
                html = Path(args.url).read_text(encoding="utf-8", errors="replace")
            else:
                html = asyncio.run(fetch_text(args.url))
        except (FetchError, ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        sys.stdout.write(html_to_markdown(html))
    return 0


if __name__ == "__main__":
    sys.exit(main())
