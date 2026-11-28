---
title: Fallback publish dates stay stable across searches
date: 2026-11-28
author: Quasarr
touches:
  - quasarr/storage/publish_dates.py
  - quasarr/storage/sqlite_database.py
  - quasarr/search/sources/templates/sf/search.py
---

## Decided

Persist synthetic publish dates in one SQLite cache scoped by site and release. The same release needs the same fallback date across searches and restarts, since changing its publish date can make a blocklisted release look new to an arr client. Expire an entry after 30 days without a sighting.

## Tried and ruled out

A per-site in-memory dictionary solves repeated searches only until restart and leaves other sources with the same moving-date problem.

## Watch out

Cache only fallback dates. Keep source-provided dates and the initial fallback format and offset chosen by each source. Distinguish release variants on shared pages. Keep raw release titles and URLs out of cache keys on disk.
