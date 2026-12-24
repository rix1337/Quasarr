---
title: Outages must never make Sonarr or Radarr disable Quasarr
author: Quasarr
date: 2026-12-19
touches:
  - docs/native-api.md
  - tests/native_api_e2e.py
  - quasarr/api/native/__init__.py
  - quasarr/api/native/downloads.py
  - quasarr/downloads/packages/__init__.py
  - quasarr/providers/jd_cache.py
  - quasarr/downloads/backends/haul.py
  - quasarr/downloads/backends/pyload.py
---

## Decided
Sonarr and Radarr back off (disable) an indexer or download client after any error they record as a failure. Quasarr outages (Quasarr down, downloader disconnected, 5xx, 429, timeouts) must therefore look like "nothing new" to them, not like errors. Only a rejected API key or an unreadable answer may count as a failure.

The legacy Newznab/SABnzbd API (the `api` and `download` paths) must keep its exact behavior, including waiting for JDownloader during an outage. The owner asked for this explicitly. Titles still start with source and status, since 2026-12-24 as emoji instead of tags in brackets. All outage handling applies to the DDL API at the `api/v1` path only.

## Watch out
- With Haul or pyLoad selected, a configured JDownloader can still hold jobs. The legacy queue then does not wait for JDownloader but keeps its last known jobs, so they never look removed. With JDownloader alone it waits.
- The native download list answers from the last state read from the downloader and sets downloader_connected false instead of returning 503. Never remove or auto-start packages based on such a stale read.
- Radarr does not fall back to another download client when one refuses a grab, unlike Sonarr. The own DDL protocol avoids this: only DDL clients ever receive DDL releases.

In the code: quasarr/providers/jd_cache.py (last known state and stale flag, only with last_known=True), quasarr/downloads/backends/haul.py and quasarr/downloads/backends/pyload.py (last known records), collect_packages for the native API in quasarr/downloads/packages/__init__.py, and the native download list endpoint.
