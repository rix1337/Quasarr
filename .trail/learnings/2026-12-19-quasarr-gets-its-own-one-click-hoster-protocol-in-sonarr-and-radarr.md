---
title: Quasarr gets its own one-click hoster protocol in Sonarr and Radarr
author: Quasarr
date: 2026-12-19
touches:
  - docs/native-api.md
---

## Decided
The proposed Sonarr and Radarr changes add a third download protocol, one-click hoster (OCH), next to Usenet and torrents. The Quasarr indexer and download client use it. The owner rejected registering Quasarr under the Usenet protocol: it is against the intent of moving from fake to real integration, because Quasarr can only work with one-click hoster style indexers and clients.

## Tried and ruled out
Reusing the Usenet protocol. It shared Usenet delay profiles and retention, and in Radarr it forced the Quasarr client to have a lower priority than every Usenet client, because Radarr sends each Usenet release to one client only and does not retry another.

## Watch out
Delay profiles carry an OCH switch and an OCH delay, and a database migration turns OCH on with no delay for existing profiles. OCH is never the preferred protocol. The Quasarr indexer test no longer needs a pinned download client: OCH releases only ever reach an OCH client.
