---
title: Serialize config and database writes with fixed lock order
date: 2026-10-19
author: Quasarr
touches:
  - quasarr/storage/config.py
  - quasarr/storage/sqlite_database.py
  - quasarr/storage/lock.py
---

## Decided

Protect INI and SQLite writes with the shared multiprocess lock, and allow lock acquisition only in config-then-database order.

Why: Setup and API workers can write concurrently, while forked or spawned processes may otherwise interleave file replacement and database updates. A fixed order prevents the two storage layers from deadlocking each other.

Config reads that cannot write take no lock. Why: every write replaces the file atomically, so a reader always sees one complete version. Searches read hostnames and the API key from many threads at once, and a blocked file lock sleeps 50 ms per retry, so locked reads made parallel sources wait for each other. A read takes the lock only when it encrypts a plaintext secret, creates the encryption key, or adds a missing section.

## Tried and ruled out

- Only the API key read without the lock: a search still lost time because every source also reads its hostname.
- Remembering the decrypted API key: it saves little once the lock is gone and keeps a secret in memory for longer.

## Watch out

Database methods never call into config storage while holding the database lock; storage mutations remain serialized across processes. Never replace the INI non-atomically while workers run, and never expose a half-filled parser on a `Config` instance: readers may hold no lock.
