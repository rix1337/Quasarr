---
title: A failed JDownloader request is not repeated on the same route
author: Quasarr
date: 2026-12-30
touches:
  - quasarr/providers/myjd_api.py
  - quasarr/providers/jd_cache.py
  - tests/test_jd_transport.py
---

## Decided
Each request goes out once per route (direct connection, then relay), always with certificate checks. A request that timed out may already have been carried out, so repeating it can add links twice.

A poll that answers from the last known state stops at the first failed list, because a partial read is thrown away anyway. Otherwise every further list waits for its own timeout and the apps give up on the poll.

## Tried and ruled out
Repeating a request without certificate checks. It was meant for a wrong clock, but a certificate failure counts as a connection error in the HTTP library and never got there. Only timeouts and broken answers did. Limiting it to certificate failures would switch on an insecure path that never worked before.

## Watch out
The fallback from the direct connection to the relay still sends the request a second time, also for added links. Queries need that fallback.
