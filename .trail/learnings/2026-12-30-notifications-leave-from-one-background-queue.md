---
title: Release notifications leave from one background queue
date: 2026-12-30
author: Quasarr
touches:
  - quasarr/providers/notifications/outbox.py
  - quasarr/providers/notifications/__init__.py
  - quasarr/downloads/__init__.py
  - quasarr/api/companion/__init__.py
  - quasarr/api/captcha/__init__.py
  - quasarr/api/native/__init__.py
---

## Decided

A grab stores its package first and never waits for a notification provider or a poster lookup. The first message and all solved, failed and disabled updates go through one queue in the main process, in order.

Why: Sonarr and Radarr wait for the grab, and solvers only see a stored package. One queue keeps a package's messages in order, so a later update can edit the original Discord message.

The queue lives in memory only. Restarting from the web UI waits a few seconds for it to empty. Being killed, or a container stop, loses what was not sent yet. The package itself is stored, so only the message is missing, and a later update is then sent as a new message.

## Watch out

- The reference to the original message is kept in memory as well as in the package. A package can be solved before its first message is sent, and then there is no package left to read the reference from.
- Storing the package and queueing its first message is one step. Otherwise a fast solver's update could get ahead of it.
- The worker and the callbacks write to the same package. Change a stored package only with the update that leaves a deleted package deleted, never by writing back an earlier copy.
- One worker means that a provider that hangs delays the other providers' messages, though it never suppresses them. In a long outage the oldest waiting messages are dropped.
- The test message in the settings and the update notice are sent directly: the first needs the result, the second runs in another process.
