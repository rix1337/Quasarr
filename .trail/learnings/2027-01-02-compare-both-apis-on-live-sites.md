---
title: Compare the old and the DDL API side by side on live sites before a release
date: 2027-01-02
author: Quasarr
touches:
  - quasarr/api/native/__init__.py
  - quasarr/storage/publish_dates.py
  - quasarr/search/sources/helpers/custom_source.py
---

## Decided

Both APIs must list the same releases with the same date and size. The search hands a feed back whole, so the DDL API cuts its pages itself. One shared reader understands every date format of the sources, for sorting and for the DDL API alike.

German sites without a time zone in their dates are read as German time only where that was seen live: a newest release dated in the future, or the same release an hour apart in feed and search.

## Tried and ruled out

Trusting the hostname tester alone: it only reads the old API, so wrong paging, lost dates and missing releases of the DDL API stay invisible. It also counts a download that was added as failed as a success.

Cutting feeds inside the search: the old API deliberately returns whole feeds.

## Watch out

Running the tester and other searches together exhausts the browser. Sites behind it then fail only from load; repeat them one at a time.

A mirror whitelist without a site's only hoster makes every download of that site fail. Empty the whitelist in a copy of the settings to test such sites.

Two sites (MB, NK) give no proof of their time zone and are still read as UTC. Changing a date can make a blocklisted release look new, so do not change a zone without proof.

The apps stop an RSS check at the first page that reaches back to the last one. New releases with an older date, as of sites that only name the day, sit further back and are never seen. The plugin for the Radarr and Sonarr images therefore reads the whole feed at once, as with the old indexer. Do not go back to pages the app can see: this is one private server, and paging only loses releases.
