---
title: Join the packages JDownloader splits a download into
author: Quasarr
date: 2026-12-26
touches:
  - quasarr/downloads/backends/jdownloader.py
  - quasarr/downloads/packages/jd_status.py
---

## Decided
All JDownloader packages with the same Quasarr ID are reported as one download. It is complete once every package is, and failed once one of them is.

Why: JDownloader puts a link it recognizes late into a package of its own. Radarr and Sonarr know a download only by its ID, so they saw the size and state of just one package. A small finished package completed the download while the rest was still running.

## Watch out
- Whether a mirror is healthy is decided over the links of all packages of the download. A dead late link of one mirror must not fail a download that another mirror can finish.
- Removal works on the packages before they are joined, so every one of them is deleted.
- A package can be in both lists while it moves to the downloads. The same native ID counts once.
