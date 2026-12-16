---
title: Sites are applied first and verified afterwards
date: 2026-12-15
author: Quasarr
touches:
  - quasarr/storage/setup/sites.py
  - quasarr/web/static/sites.js
  - quasarr/web/static/sites-common.js
  - quasarr/web/static/site-page.js
---

## Decided

Pasted lines that name their site (`XY = address`) are planned and applied without any network call. The client undoes an apply with the returned previous addresses instead of asking before it. Only addresses without a key are identified over the network, one request per address, so results appear as they finish. After applying, each built-in site runs only its own feed once to confirm the address.

Why: Checking every named line against all templates before adding made a full list import take minutes with no feedback, although the list already says which site each address belongs to. Re-imports mostly move addresses, so the plan reports new, moved, unchanged and invalid lines before anything is saved.

Every site is shown as three parts, Address, Login and Reader (the template), and has its own site page. The old hostnames page URL redirects to the new sites overview.

## Watch out

Moving an address keeps its login because logins live in per-site config sections; keep them keyed by site, not by address. The plan endpoint must stay free of network calls. Unnamed addresses stay capped per request because each check loads the site.
