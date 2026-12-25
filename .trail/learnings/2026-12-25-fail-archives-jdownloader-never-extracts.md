---
title: Fail archives that JDownloader never extracts
author: Quasarr
date: 2026-12-25
touches:
  - quasarr/downloads/packages/unextracted.py
  - quasarr/downloads/backends/jdownloader.py
---

## Decided
A Quasarr archive that is fully downloaded but not extracted fails after 30 observed minutes, so Radarr and Sonarr grab another release.

Why: Mirrors can name the parts of one archive differently. JDownloader then sees no complete archive and reports neither an extraction nor an error, and the package stayed in the queue forever.

## Watch out
- JDownloader extracts one archive after another, so an extraction in any package restarts the wait. Never count from the package age.
- Unneeded recovery volumes stay without a `finished` value. They only count as missing while bytes are missing.
- Partly extracted packages and packages without a Quasarr ID are never failed by this rule.
