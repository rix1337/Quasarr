---
title: Anime is supported but the Anime series type in Sonarr is not
date: 2026-12-29
author: Quasarr
touches:
  - quasarr/web/help.py
  - quasarr/web/categories.py
  - quasarr/search/__init__.py
---

## Decided

Users must set every show in Sonarr, including anime, to the Standard series type. The help page states this and the default anime search category links to it.

Why: With the Anime series type, Sonarr searches by absolute episode number, which only a few sources can answer. It sends a season search only when the indexer setting Anime Standard Format Search is on, so season packs go missing. The warning was dropped from the README when absolute numbering was added, and a user then reported missing season packs as a bug.

## Watch out

Absolute episode search remains for the native API and the sources that declare it. Its presence does not mean the Anime series type is supported. Season searches return season packs; episode searches return only single episodes.
