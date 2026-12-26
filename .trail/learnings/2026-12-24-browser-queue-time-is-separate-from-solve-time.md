---
title: A busy browser queues requests, and turning one away means not now rather than failed
date: 2026-12-24
author: Quasarr
touches:
  - quasarr/providers/solver_transport.py
  - quasarr/constants/__init__.py
  - quasarr/search/sources/helpers/custom_source.py
  - quasarr/providers/hostname_issues.py
  - quasarr/downloads/__init__.py
  - quasarr/search/__init__.py
  - quasarr/api/native/__init__.py
---

## Decided

The browser runs two commands at once and queues the rest. Every command that launches or drives a browser gets a fixed queue allowance on top of its own timeout, and tells the browser about it, so the browser drops a command unsolved once its caller has stopped waiting.

Why: overlapping searches used to spend their timeout in the queue. The caller gave up, the browser still solved the page for nobody, and that kept the queue full for the next request.

A solve gets at least the session timeout even when the search budget is shorter. A search that outlives the response deadline still fills the cache for the next one. It may start browser commands for one more minute after the deadline and none after that.

Why: a search with many results kept its browser session open for minutes after its response was sent. The limit of two commands does not cover open sessions, so frequent searches piled up browsers.

At most five commands wait. The browser answers any more, and those that waited too long, with status 429. Quasarr keeps that status to itself: a grab is reported as not submitted and nothing is stored, the site gets no issue, and the incomplete search result is not cached.

Why: sources answer a failed request with an empty result, so a busy browser looked like a release without links. It was stored as failed, and Radarr or Sonarr could blocklist a working release.

## Tried and ruled out

Running three commands at once. The owner kept the limit at two and preferred the queue.

## Watch out

Never pass the 429 on to Radarr or Sonarr; they disable an indexer that answers with it.

Because sources swallow the exception, its type alone does not reach the grab or the search. The busy state is tracked per operation in a context variable, which threads started by a source do not inherit.

The runtime's connection limit must stay well above its solve limit. Queued commands hold their connection, and a full socket turns away health checks as well.

The allowance is not part of slow mode: the wait depends on other requests, not on the site.
