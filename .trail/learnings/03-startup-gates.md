---
title: Gate application startup through ordered setup
date: 2026-10-19
author: Quasarr
touches:
  - quasarr/__init__.py
  - quasarr/storage/setup/__init__.py
  - quasarr/storage/setup/downloader.py
  - quasarr/downloads/backends/config.py
---

## Decided

Keep prerequisite setup blocking and separate from the main API.

Why: Later checks depend on persisted configuration and verified services. One listener serves only the current setup step until prerequisites are complete. Swapping Bottle applications keeps the port bound without exposing a partially initialized runtime. A configured downloader is required to fulfill grabs. JDownloader, Haul and pyLoad are equal choices, so none is assumed when no selection is stored. Installations from before the choice are recorded as JDownloader users once at startup, which spares them the setup page.

## Watch out

Create the API key before the first site setup page. That page already uses protected endpoints, so delaying key creation until the main app starts locks out fresh installs.

The full API starts only after required gates finish. Skippable prerequisites record explicit skip state. A backend switch changes new submissions only.
