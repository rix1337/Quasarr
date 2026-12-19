---
title: Tag browser navigation chains per request and pass HE helper context in the fragment
author: Quasarr
date: 2026-12-19
touches:
  - quasarr/providers/utils.py
  - quasarr/downloads/sources/helpers/redirect.py
  - quasarr/search/sources/templates/wd.py
  - quasarr/api/captcha/__init__.py
---

## Decided

Every redirect resolution that reads the solver browser's navigation chain makes its own recorder with a fresh token and only trusts a chain carrying that token. The read script also clears the window name.

Why: the window name survives not only cross-origin navigation but also every later request in the same browser session. WD resolves all mirrors of a release in one session, so the first container ever visited (the ddownload mirror) was returned for every later link, and rapidgator-only categories failed after decryption.

HE helper links carry the transfer URL, package ID, title and password in the URL fragment instead of the query string. The helper reads the fragment first and the query second.

Why: HE answers every URL with a query string with a 301 to the bare release page, so the helper never saw its context and stayed idle.

## Watch out

An untagged chain is ignored when a token is given; a chain from a previous request must never be attributed to the current link.

The HE helper must keep trying to submit after the unlock form is isolated. HE enables "View links" only after its own verification finishes, which is later than the first mount. The helper source lives in the companion userscript repository; regenerate the full output after changing it.
