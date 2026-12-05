---
title: Retain Filecrypt solver failures for manual CAPTCHA solving
author: Quasarr
date: 2026-10-31
touches:
  - quasarr/api/sponsors_helper/__init__.py
  - tests/test_sponsors_helper_api.py
---

## Decided

Keep an existing protected Filecrypt package available for manual CAPTCHA solving when automatic resolution is inconclusive. Preserve the record and disable automatic helper selection. Paid solver exhaustion does not prove that a container is unavailable; retaining its links lets the browser userscript complete the download and keeps clients from blocklisting it. A confirmed offline result can still be recorded as a terminal failure.

The protected record determines whether a helper failure or disable callback can still change package state. If another flow already solved, failed, or removed the package, return 404 before changing history, sending notifications, or incrementing failure statistics. This preserves the first outcome and its reason when the helper finishes late.

## Tried and ruled out

The former helper failure endpoint marked packages failed and deleted their protected records after solver exhaustion. The supplied logs showed that clients then removed and reacquired those downloads. Changing only the helper would have left older helper versions able to trigger that behavior.

## Watch out

Apply the fallback to both explicit helper failure callbacks and empty or invalid helper download payloads. Preserve other crypters' terminal failures, including native episode-selection errors. The disabled flag stops helper retries while protected records remain available for manual solving. Persist notification references after updating the manual-fallback notification.
