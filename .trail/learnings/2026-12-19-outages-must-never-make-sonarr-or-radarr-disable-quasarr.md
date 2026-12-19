---
title: Outages must never make Sonarr or Radarr disable Quasarr
author: Quasarr
date: 2026-12-19
touches:
  - docs/native-api.md
  - docs/native-api.openapi.yaml
  - tests/native_api_e2e.py
  - quasarr/api/native/__init__.py
  - quasarr/api/native/downloads.py
  - quasarr/downloads/packages/__init__.py
  - quasarr/providers/jd_cache.py
---

## Decided
Sonarr and Radarr back off (disable) an indexer or download client after any error they record as a failure. Quasarr outages (Quasarr down, JDownloader disconnected, 5xx, 429, timeouts) must therefore look like "nothing new" to them, not like errors. Only a rejected API key or an unreadable answer may count as a failure.

## Watch out
- The native download list answers from the last state read from JDownloader and sets jdownloader_connected false instead of returning 503. Never remove or auto-start packages based on such a stale read.
- Radarr does not fall back to another download client when one refuses a grab, unlike Sonarr, so the Radarr indexer test requires the Quasarr client to have the lowest Usenet priority.

In the code: quasarr/providers/jd_cache.py (last known state, stale flag), quasarr/downloads/packages/__init__.py (side effects skipped when stale), and the native download list endpoint.
