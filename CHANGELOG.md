# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security

- Cache lookups (`/hash/...` and cached reads in `/url/...`) only open cache files that already exist; a file is created only after a page is fetched successfully. `/hash/{service}/{domain}/{hash}` validates the domain and hash and returns 400 for malformed values.

### Added

- FastAPI service that fetches a page, strips scripts and styling, and returns clean Markdown (`md`) or raw HTML (`raw`).
- SQLite page cache with lookup by URL hash and a `refresh` option.
- Background site crawls by sitemap or by following links, with an optional Redis-backed worker.
- Optional structured JSON extraction through an OpenAI-compatible model.
- Optional API-key authentication, Dockerfile and Docker Compose setup.

[Unreleased]: https://github.com/Skelf-Research/mdcrawl/commits/main
