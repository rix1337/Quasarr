---
title: Haul packages start beside the polls, one after another
author: Quasarr
date: 2026-12-30
touches:
  - quasarr/downloads/backends/haul.py
  - quasarr/downloads/backends/haul_packages.py
---

## Decided
One background worker drops the unwanted mirrors and starts the package. A poll only hands the job over and keeps showing the link check.

Why: Haul deletes links one request at a time, and the apps wait for the queue answer. A release with three mirrors held that answer for as long as all deletions took. The download itself starts no sooner.

The worker keeps the lock shared with removals for a whole start, and reads the job and the package again under it. So a removed job never starts, and two processes never start one twice. A poll never waits for that lock.

## Tried and ruled out
- Deleting links in parallel. A real Haul was not faster that way.

## Watch out
- A package that starts between the two reads of a poll is in both. The later read counts, or the whole queue looks unavailable for a moment.
- Stop at the first failed deletion. If later ones succeed, the link left behind can pass for a small complete mirror.
- Nothing about a start is stored. After a restart the next poll chooses again from the links that are left.
- The owner check also guards file deletion. Any faster version has to agree with comparing every package.
