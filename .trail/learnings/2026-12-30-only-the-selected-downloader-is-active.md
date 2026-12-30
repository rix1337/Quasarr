---
title: Only the selected downloader is active, all others disconnect by themselves
author: Quasarr
date: 2026-12-30
touches:
  - quasarr/downloads/backends/__init__.py
  - quasarr/downloads/backends/lifecycle.py
  - quasarr/downloads/backends/jd_connection.py
  - quasarr/downloads/packages/__init__.py
  - quasarr/storage/setup/downloader.py
---

## Decided
Quasarr uses exactly one downloader, the selected one. Selecting another one disconnects the rest without a further step. They are not contacted, checked, listed or logged, and their settings stay saved for switching back.

Why: The maintainer decided that two downloaders side by side were overengineered. Keeping the old one connected for its remaining jobs needed special cases for waiting, duplicates, deletion and outages, and a user who had moved to Haul kept getting connection errors from a JDownloader that was switched off.

This replaces two older notes: a configured JDownloader no longer keeps its jobs in the queue beside Haul or pyLoad, and a switch no longer affects new grabs only.

## Tried and ruled out
A Disconnect button for JDownloader with an undo. It added a step for something that should happen on its own, and the parallel mode behind the problem stayed.

## Watch out
Jobs still running in the old downloader finish there, but Quasarr does not show or report them until that downloader is selected again. The help page tells users to let them finish first.

Jobs of an unselected Haul or pyLoad cannot be deleted in Quasarr. They must not block saving a new address, or a dead server could never be replaced.

Anything that waits for JDownloader has to stop waiting once another downloader is selected.
