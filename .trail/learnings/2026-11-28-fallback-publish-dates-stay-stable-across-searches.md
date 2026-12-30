---
title: Fallback publish dates stay stable across searches
date: 2026-11-28
author: Quasarr
touches:
  - quasarr/storage/publish_dates.py
  - quasarr/storage/sqlite_database.py
  - quasarr/search/__init__.py
  - quasarr/search/sources/templates/sf/search.py
---

## Decided

Persist synthetic publish dates in one SQLite cache scoped by site and release. The same release needs the same fallback date across searches and restarts, since changing its publish date can make a blocklisted release look new to an arr client. Expire an entry after 30 days without a sighting.

Sources only estimate a date. The search stores one source's estimates in one transaction, before the result is cached or returned, and the APIs do the same for the dates they fill in. A repeated search writes a sighting at most once a day.

Why: a transaction per release waited for the disk several times per row while it held the database lock, so on slow storage one search took seconds and blocked queue requests.

## Tried and ruled out

A per-site in-memory dictionary solves repeated searches only until restart and leaves other sources with the same moving-date problem.

## Watch out

Cache only fallback dates. Keep source-provided dates and the initial fallback format and offset chosen by each source. Distinguish release variants on shared pages. Keep raw release titles and URLs out of cache keys on disk.

An estimate is not stable until it is stored. Every path that shows one must store it first. Do not batch through thread or context state: threads started by a source do not inherit it.

The stored sighting can be a day old, so the expiry adds that day. Without it, a release seen within the last 30 days could still get a new date.
