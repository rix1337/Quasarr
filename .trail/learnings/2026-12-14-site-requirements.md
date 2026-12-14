---
title: Use one assessment of missing settings across the web UI
date: 2026-12-14
author: Quasarr
touches:
  - quasarr/storage/setup/sites.py
  - quasarr/web/static/site-requirements.js
---

## Decided

Overview, Sites and the template editor share one check for missing site settings. Counting sites independently on Overview let a site appear ready while Sites still reported a missing service. Show every missing service and login together so users can see what remains after each fix.

## Watch out

Sites that accept either Radarr or Sonarr need only one of them. A saved template can still need settings. During startup, guide users to the next setup step because the settings pages are unavailable until setup finishes.
