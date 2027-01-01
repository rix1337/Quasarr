---
title: Import warnings need matching history before automatic cleanup
author: Quasarr
date: 2027-01-01
touches:
  - quasarr/downloads/packages/import_cleanup.py
  - quasarr/downloads/backends/haul.py
---

## Decided

Require the latest history for every movie or episode associated with the download to confirm import before purging its remaining files. A season pack can have imported some episodes while still missing others. Use the same download identifier in the queue, import history, and downloader.

## Tried and ruled out

The no-eligible-files warning alone cannot prove that anything imported. The applications also emit it when a download has no usable media.

## Watch out

Automatic cleanup has no reason to guess by title. Haul already removes the owned job folder when file deletion is requested, and it persists pending removal so a temporary failure can be retried.

Keep the minute-by-minute check quiet, including diagnostics from the API and downloader methods it calls. Log a single translated message when a package is successfully removed. Scope suppression to the cleanup worker so it does not hide diagnostics from interactive requests or other workers.
