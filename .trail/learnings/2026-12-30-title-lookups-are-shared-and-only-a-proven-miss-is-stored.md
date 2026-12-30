---
title: Sources share one title lookup, and only a proven miss is remembered
date: 2026-12-30
author: Quasarr
touches:
  - quasarr/providers/imdb_metadata.py
  - quasarr/providers/solver_transport.py
---

## Decided

Sources asking for the same title in the same language share one lookup. A missing title is remembered for six hours, and only when every page asked for loaded completely and listed no such title.

Why: each source used to ask on its own and a miss was never kept, so one title without a localized name filled the browser queue on every search. A failed request, a busy browser or a challenge page says nothing about the title, and remembering it would hide releases for hours. Six hours is a compromise: titles are added over days, but a new one should be found the same day.

The miss has its own row next to the metadata. Older versions never read it, and writing it cannot overwrite metadata stored at the same moment.

## Watch out

If the direct request fails and only the browser page loads, the miss is not stored. The browser cannot reliably ask for the language, so its page alone is weaker evidence.

Those who wait leave at their own deadline. That search was not tried rather than empty, so it is marked like a busy browser and not cached. The busy state does not cross threads and has to be passed on.

A lookup that failed quickly is tried once more for everyone who waited. A slow failure is not, because that would double the wait.
