# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub:
**Security** tab → **Report a vulnerability**
(https://github.com/Skelf-Research/mdcrawl/security/advisories/new).

Do not open a public issue. Include steps to reproduce and the version or
commit you tested. We will acknowledge the report and keep you updated while
we work on a fix.

## Supported versions

Only the latest commit on `main` is supported.

## Deployment notes

mdcrawl fetches arbitrary URLs on request. Anyone who can call the API can make
the server fetch addresses it can reach, including internal ones. Bind it to
localhost (the default), set `MDCRAWL_API_KEYS` before exposing it, and run it
on a network where that is acceptable.
