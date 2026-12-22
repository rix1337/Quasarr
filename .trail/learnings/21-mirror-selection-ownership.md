---
title: Let source signals choose mirrors and the downloader test liveness
date: 2026-10-19
author: Quasarr
touches:
  - quasarr/search/sources/templates/wx/download.py
  - quasarr/downloads/__init__.py
  - quasarr/downloads/mirror_filters.py
  - quasarr/downloads/backends/haul_paths.py
---

## Decided

Prefer source-provided green container signals, pass the chosen link set to the selected downloader, and let it own premium hoster verification.

Why: Direct probing cannot reliably distinguish a live premium link from a deleted file that still answers successfully. A green container signal remains the strongest available source evidence, even when resolving it may require CAPTCHA. Dead selections are deliberately reported as a failed download so the *arr client can blacklist and retry. When source signals provide no usable recency or liveness evidence, the fallback may choose the first eligible option without pretending it was verified.

## Tried and ruled out

Accepting only link sets whose URLs name contiguous archive parts for Haul. Most hoster links are opaque IDs or end in a page suffix, so ordinary releases were rejected. Haul resolves names and availability after staging, as JDownloader does, and the mirror is chosen from that.

## Watch out

Haul requires every link of a package. Keep one complete hoster and never combine parts across hosters, since separate uploads can be packed differently.


WX selection never merges unrelated mirror uploads or invents direct-link liveness; it preserves source evidence and hands terminal failures back to the *arr retry path.
