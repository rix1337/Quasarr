---
title: Quasarr gets its own direct download protocol in Sonarr and Radarr
author: Quasarr
date: 2026-12-19
touches:
  - docs/native-api.md
  - docs/ddl-api.md
  - quasarr/api/native/__init__.py
---

## Decided
The proposed Sonarr and Radarr changes add a third download protocol, direct download (DDL), next to Usenet and torrents. The Quasarr indexer and download client use it. The owner rejected registering Quasarr under the Usenet protocol: it is against the intent of moving from fake to real integration, because Quasarr can only work with one-click hoster style indexers and clients.

The native API is an open spec, the DDL API, that any direct download server can implement, and the Sonarr and Radarr side is a generic DDL API indexer and client with a Quasarr preset. Upstream will not accept an integration that only fits one project. Quasarr serves DDL API version 1 at the `api/v1` path, so the client's optional API path field can ship prefilled with that value; the owner did not want a new integration to start at a v2 path. The legacy Newznab and SABnzbd paths (the `api` and `download` paths) stay exactly as they are and can be removed once Sonarr and Radarr ship DDL API support.

## Tried and ruled out
Calling it one-click hoster (OCH). The owner chose direct download (DDL), the term arr users already use, which also covers servers that are not one-click hoster tools.

Serving the DDL API at a bare `v1` path. The owner wants the `api/v1` path as the default API path. An earlier beta also served the legacy API at the `api/v1` path; that alias was dropped before any stable release, so the `api/v1` path now belongs to the DDL API.

Reusing the Usenet protocol. It shared Usenet delay profiles and retention, and in Radarr it forced the Quasarr client to have a lower priority than every Usenet client, because Radarr sends each Usenet release to one client only and does not retry another.

## Watch out
Delay profiles carry a DDL switch and a DDL delay, and a database migration turns DDL on with no delay for existing profiles. DDL is never the preferred protocol. The indexer test no longer needs a pinned download client: DDL releases only ever reach a DDL client.

Vendor details stay out of the spec: discovery reports the server name, health check names are server-defined, IDs are opaque, and `sources` is an optional extension listed in `extensions`.

Sonarr and Radarr maintainers have turned down every new protocol so far (JDownloader, AirDC++, eD2k), most recently in 2026 with "no plans for supporting other protocols". They also refuse screen-scraping integrations and AI-written issues. The upstream proposal must start as a human-written issue that asks for agreement before any PR.

Clients never delete a download's files themselves: JDownloader's save folder can be shared, and an arr deletes recursively. Removal goes through the API with `delete_data`, and Quasarr deletes only that package's files. Release dates are always sent (the legacy stable fallback when the source has none), because the arrs recognize releases by title, date and indexer in blocklist and pending checks.
