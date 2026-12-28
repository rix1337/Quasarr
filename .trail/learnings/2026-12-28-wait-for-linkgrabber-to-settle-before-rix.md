---
title: Wait for LinkGrabber to settle before starting JDownloader packages
author: Quasarr
date: 2026-12-28
touches:
  - quasarr/downloads/backends/jdownloader.py
  - tests/test_jd_backend.py
---

## Decided
Keep the workaround at Quasarr's JDownloader auto-start boundary. Give LinkGrabber 15 seconds of observed idle before moving a staged package so late links have time to arrive.

## Tried and ruled out
PR #580 grouped split packages by Quasarr ID. That gives Quasarr responsibility for reconciling mirror health and completion across packages. The chosen workaround only delays the move.

## Watch out
Polled idle is a heuristic. Late links can outlast the grace window, so the reporter's beta test is needed.

In the code: quasarr/downloads/backends/jdownloader.py
