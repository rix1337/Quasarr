---
title: Unreleased work carries no upgrade code and no old names
author: Quasarr
date: 2026-12-22
touches:
  - quasarr/downloads/backends/job_store.py
  - quasarr/downloads/backends/links.py
  - quasarr/downloads/backends/locations.py
---

## Decided
Code that never shipped in a release gets the names and tables it should have, even when a beta or an earlier commit used others. Parts shared by several downloaders have neutral names.

Why: The owner treats a name that is "historical" before the first release as tech debt from day one. Nobody depends on it, so there is nothing to stay compatible with.

## Tried and ruled out
- Keeping Haul names for shared code when pyLoad was added, with a comment that they are historical.
- Adding missing columns to the job tables of earlier betas. Beta jobs are forgotten instead.

## Watch out
- This only holds for unreleased work. Settings and package IDs of released versions still have to survive an update.
