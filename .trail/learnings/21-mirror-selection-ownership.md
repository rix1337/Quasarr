---
title: Let source signals choose mirrors and the downloader test liveness
date: 2026-10-19
author: Quasarr
touches:
  - quasarr/search/sources/templates/wx/download.py
  - quasarr/search/sources/templates/sf/download.py
  - quasarr/downloads/__init__.py
  - quasarr/downloads/mirror_filters.py
  - quasarr/downloads/backends/links.py
  - quasarr/downloads/backends/pyload.py
---

## Decided

Prefer source-provided green container signals, pass the chosen link set to the selected downloader, and let it own premium hoster verification.

Why: Direct probing cannot reliably distinguish a live premium link from a deleted file that still answers successfully. A green container signal remains the strongest available source evidence, even when resolving it may require CAPTCHA. Dead selections are deliberately reported as a failed download so the *arr client can blacklist and retry. When source signals provide no usable recency or liveness evidence, the fallback may choose the first eligible option without pretending it was verified.

pyLoad checks almost no link before downloading it. Keep the other complete mirrors in its collector and start the next one when a mirror fails, because reporting the first dead mirror as a failed release would discard working ones.

SF marks every season and episode link online, offline or partly online in its own release data. Skip offline and partly online mirrors before resolving them, and fail the release when no other allowed mirror is left. A container with missing files costs the user a CAPTCHA and still cannot complete. Links without a mark stay eligible.

## Tried and ruled out

Waiting up to two minutes for pyLoad's link check, as with Haul. Only a couple of its plugins still have the function its check calls, so every release waited for nothing and then started a dead mirror as readily as a live one.

Starting folder links in pyLoad. It opens them only in the queue, where the new packages start at once in folders of their own.

Accepting only link sets whose URLs name contiguous archive parts for Haul. Most hoster links are opaque IDs or end in a page suffix, so ordinary releases were rejected. Haul resolves names and availability after staging, as JDownloader does, and the mirror is chosen from that.

## Watch out

Haul requires every link of a package. Keep one complete hoster and never combine parts across hosters, since separate uploads can be packed differently.


WX selection never merges unrelated mirror uploads or invents direct-link liveness; it preserves source evidence and hands terminal failures back to the *arr retry path.
