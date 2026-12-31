---
title: Tests share lock files with every other Quasarr and test run on the machine
date: 2026-12-31
author: Quasarr
touches:
  - quasarr/storage/lock.py
  - quasarr/downloads/backends/haul.py
  - tests/test_haul_backend.py
  - tests/test_native_api_haul.py
---

## Decided

A test that depends on a lock being free uses its own lock file in its temporary directory. The production locks stay in the system temporary directory, because that shared path is what makes separate processes exclude each other.

Why: Parallel test runs and a running Quasarr hold the same locks. A Haul poll never waits for the removal lock and leaves the removal to a later poll, so tests that expect one poll to finish it failed at random. This looked like a race in the downloader but was not.

## Watch out

The other locks are waited for, so sharing them only makes parallel runs about twice as slow. Give each run its own `TMPDIR` to avoid that.

A form token depends on the session cookie of the last request in the same thread. A test that builds one outside a request must reset the request first, or the order of the tests decides the result.
