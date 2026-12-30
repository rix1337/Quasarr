---
title: Compress only responses without secrets and cache only the exact build's assets
author: Quasarr
date: 2026-12-30
touches:
  - quasarr/providers/web_server.py
  - quasarr/api/packages/__init__.py
  - quasarr/web/layout.py
  - quasarr/web/static/packages.js
  - tests/test_web_transfer.py
---

## Decided

Compress the static text files and the packages refresh, never whole pages. Pages hold the API key and the form token next to release titles that other sites control. Compressing them together would let the response size reveal the secrets (BREACH).

Browsers keep an asset for good only when its URL carries the release plus a digest of all assets. The release alone is not enough: beta builds and development edits change files without changing it. One digest covers all assets because the language script reuses its own tag for the catalogs it loads.

The packages refresh gives up after 60 seconds, not after 10 like the CAPTCHA count. A single JDownloader request may take 30 seconds, and a shorter limit would cancel every refresh of a slow but working downloader.

## Watch out

- Before compressing another response, check that it holds no API key, token or password beside text from outside.
- The compressed and the plain copy need different ETags, and byte ranges always address the plain file.
