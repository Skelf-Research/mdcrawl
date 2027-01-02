# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- `recursive_crawl` no longer treats `/docs-old` as being under `/docs` (#15).
- Cache keys keep the case of the path and query, so `/Foo` and `/foo` are no longer treated as the same page. Existing cache entries are refetched once (#13).
- `sitemap_crawl` no longer downloads `/sitemap.xml` twice (#21).
- Pages that declare their encoding only in `<meta charset>` are decoded correctly instead of as UTF-8 (#14).

### Added

- `MDCRAWL_CACHE_TTL` makes cached pages expire after a configurable number of seconds (#2).
- `sitemap_crawl` reads gzipped sitemaps (`.xml.gz`) (#17).
- `sitemap_crawl` uses every sitemap listed in `robots.txt`, not just the first (#16).
- `mdcrawl convert` accepts a local HTML file or `-` for stdin (#19).

- FastAPI service that fetches a page, strips scripts and styling, and returns clean Markdown (`md`) or raw HTML (`raw`).
- SQLite page cache with lookup by URL hash and a `refresh` option.
- Background site crawls by sitemap or by following links, with an optional Redis-backed worker.
- Optional structured JSON extraction through an OpenAI-compatible model.
- Optional API-key authentication, Dockerfile and Docker Compose setup.

### Fixed

- Invalid numeric settings are reported by name at startup (#18).

[Unreleased]: https://github.com/Skelf-Research/mdcrawl/commits/main
