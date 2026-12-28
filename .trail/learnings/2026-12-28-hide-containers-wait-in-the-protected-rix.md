---
title: Hide containers wait in the protected queue and are resolved together
date: 2026-12-28
author: Quasarr
touches:
  - quasarr/downloads/linkcrypters/hide.py
  - quasarr/downloads/__init__.py
  - quasarr/api/companion/__init__.py
---

## Decided
Hide links are no longer resolved while a release is grabbed. They are stored as a protected package: without automatic solving the userscript opens them, with it the browser runtime resolves them from the queue. This follows the earlier AL move.

A release often carries several Hide containers, one per hoster. The runtime resolves all of them in one attempt and merges the links, because that is what the grab did before.

When the runtime runs out of attempts, the package stays for the userscript. Only a confirmed dead container or a missing episode fails the release.

## Tried and ruled out
Asking the runtime directly during the grab. It would have kept the old timing, but the maintainer prefers the one queue shared with AL.

Holding a release back when one of its links keeps failing. The remaining links were always passed on before.

## Watch out
The pinned runtime must contain the merged Hide resolver, so never go back to an older pin. Older runtimes open only the first container and fail the release when that one is dead.

In the code: quasarr/downloads/linkcrypters/hide.py, quasarr/api/companion/__init__.py (`exhausted` in the fail callback).
