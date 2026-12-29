# Quasarr native API (`/api/v1`)

Quasarr serves the [DDL API v1](https://github.com/rix1337/DDL-API) at `/api/v1`.

The DDL API is written so that any DDL server can implement it and any client can use it. This page covers what is specific to Quasarr: its base URL, its `sources` extension, its health checks and how it behaves when the downloader is away.

Quasarr downloads with JDownloader, Haul or pyLoad, whichever is selected under **Settings → Downloader**. Where this page says "the downloader", it means the selected one. The machine-readable contract is [`ddl-api.openapi.yaml`](https://github.com/rix1337/DDL-API/blob/main/ddl-api.openapi.yaml) (OpenAPI 3.1).

## Contents

- [Overview and goals](#overview-and-goals)
- [Sonarr and Radarr support](#sonarr-and-radarr-support)
- [Authentication](#authentication)
- [Versioning and compatibility](#versioning-and-compatibility)
- [Conventions](#conventions)
- [Discovery and capabilities](#discovery-and-capabilities)
- [Endpoints](#endpoints)
- [Release IDs](#release-ids)
- [Search-time and post-grab information](#search-time-and-post-grab-information)
- [Download state machine](#download-state-machine)
- [CAPTCHA and interaction handling](#captcha-and-interaction-handling)
- [Pagination, filtering and conditional requests](#pagination-filtering-and-conditional-requests)
- [Idempotent grabs](#idempotent-grabs)
- [Errors](#errors)
- [Security notes](#security-notes)
- [Efficiency notes](#efficiency-notes)
- [Migration from Newznab and SABnzbd](#migration-from-newznab-and-sabnzbd)
- [Troubleshooting](#troubleshooting)

## Overview and goals

The native API lives at `/api/v1` on the same port as the Quasarr web UI. It is additive.

- The Newznab-compatible indexer API and the SABnzbd-compatible download client API at `/api` are unchanged. Existing Radarr, Sonarr, Lidarr and Magazarr setups keep working.
- The legacy paths stay exactly as they are: `/api` (GET and POST) and `/download/`. Once Sonarr and Radarr ship DDL API support, the legacy API can be retired; until then it is not changed.
- Both APIs share the same search, download and package logic. A download created through one API appears in the other.
- Legacy titles start with their source as letter emoji (for example `🆇🆇 Synthetic.Show.S01E01.1080p.WEB-GRP`), and titles in the legacy queue start with a status emoji (for example `🔒 …`). The native API returns the plain title and moves this information into typed fields.

Goals:

- **Stable release identity.** A release gets an opaque `release_id` that stays the same across searches and restarts.
- **Untouched titles.** Titles carry no source prefixes, mirror markers or status text.
- **Explicit states.** A download has a `state`, a `stage` and, when needed, an `interaction` object. A pending CAPTCHA is a state, not an error.
- **Typed unknowns.** A value Quasarr does not know is `null`, never a guess.
- **One request per grab.** `POST /api/v1/downloads` takes a `release_id` and returns the download. No NZB upload round trip.

## Sonarr and Radarr support

> **Status: proposed, not released.**
>
> An DDL API indexer and download client for Sonarr and Radarr, with a Quasarr preset, exist only as **proposed upstream changes on fork branches**. They are **not** part of any Sonarr or Radarr release.
>
> Until those changes are merged and released upstream, keep the legacy setup: add Quasarr to Sonarr and Radarr as a **Newznab** indexer and a **SABnzbd** download client.

The native API itself ships with Quasarr and is usable now by any HTTP client.

![Proposed native Sonarr and Radarr support: the apps talk to Quasarr's native API through a built-in indexer and download client.](images/native-integration.svg)

How the proposed Sonarr and Radarr changes behave, so you know what to expect if they are released:

- **No failure marks for outages.** Sonarr and Radarr temporarily disable an indexer or download client after errors. The DDL API indexer returns no results instead of failing when the server is unreachable, times out, or answers 5xx or 429. The download client keeps showing the last queue it read. Only a rejected API key or an unreadable answer counts as a failure.
- **CAPTCHAs are warnings, not failures.** A download waiting for a CAPTCHA shows as a warning in the queue with a link to Quasarr's CAPTCHA page. It continues once the CAPTCHA is solved and is never blocklisted for it.
- **Generic, with a Quasarr preset.** The indexer and download client speak the DDL API, not Quasarr in particular. Their API path field ships prefilled with `/api/v1`, so a Quasarr base URL is all they need.
- **Its own download protocol.** The changes add a third download protocol, *direct download* (DDL), next to Usenet and torrents. The DDL API indexer returns DDL releases, and only a DDL download client receives them, so Usenet and torrent clients never see Quasarr releases and no client priority setup is needed. Delay profiles get a DDL switch and a DDL delay. A database migration enables DDL in existing delay profiles with no delay.

## Authentication

Every `/api/v1` route requires the Quasarr API key. This is the same key the legacy Newznab and SABnzbd APIs use. Find or regenerate it in the Quasarr web UI under **Settings → Arr connection**. Regenerating it invalidates the old key for both APIs.

Send the key in the `X-Api-Key` header:

```sh
curl -H "X-Api-Key: $QUASARR_API_KEY" http://quasarr.invalid:8080/api/v1
```

`Authorization: Bearer <key>` works too. Unlike the legacy API, `/api/v1` refuses an `apikey` query or form parameter with `401 api_key_in_query`, because URLs end up in proxy logs and browser history.

| Situation | Status | `error.code` |
| --- | --- | --- |
| No key sent | `401` | `unauthorized` |
| Wrong key | `403` | `forbidden` |

Unknown paths below `/api/v1` also require the key: without it they answer `401` or `403`, not `404`. The API key never appears in any response.

## Versioning and compatibility

- **Major version in the path.** `/api/v1` is DDL API version 1. A breaking change gets a new path.
- **Full version in every response.** The `X-DDL-API-Version` header (currently `1.0.0`) and the `api_version` field of `GET /api/v1` report the version.
- **Additive changes.** New fields, new endpoints, new download states, new stages, new warnings, new interaction types and new error codes can appear within version 2.

Client rules:

- Ignore unknown fields.
- Treat an unknown `state` as "in progress, not importable". Treat an unknown `stage` as opaque text.
- Treat an unknown `warnings` entry, `interaction.type` or `error.code` as informational. Fall back on the HTTP status.
- Read `capabilities` from `GET /api/v1` instead of assuming features.

## Conventions

- Content type is `application/json; charset=utf-8`. Request bodies must be JSON objects sent with `Content-Type: application/json`.
- JSON responses carry `Cache-Control: no-store` and `X-DDL-API-Version`.
- Timestamps are ISO 8601 in UTC with a `Z` suffix (for example `2024-01-01T10:00:00Z`).
- Sizes are integer bytes. `null` means unknown.
- List parameters accept repeated parameters, comma-separated values, or both: `?state=queued&state=failed` equals `?state=queued,failed`.
- `offset` and `limit` outside their range are clamped to the nearest allowed value without an error. Other integer parameters below their minimum, and any non-integer value, return `400 invalid_parameter`.
- Source keys are lowercase short identifiers everywhere in JSON (for example `xx`).

## Discovery and capabilities

Start with `GET /api/v1`. It returns the DDL API version, the Quasarr version, a capability map and the extensions Quasarr offers:

```json
{
  "api": "ddl",
  "api_version": "1.0.0",
  "server": {"name": "Quasarr", "version": "9.9.9"},
  "extensions": ["sources"],
  "capabilities": {
    "search": {
      "parameters": ["category", "imdb_id", "season", "episode", "absolute_episode", "air_date", "q", "offset", "limit"],
      "id_types": ["imdb"],
      "recent_releases": true,
      "max_limit": 1000
    },
    "releases": {"stable_ids": true, "details": true},
    "downloads": {
      "create": true,
      "idempotent_create": true,
      "remove": true,
      "batch_remove": true,
      "retry": true,
      "batch_read": true,
      "conditional_requests": true,
      "states": ["awaiting_interaction", "queued", "downloading", "paused", "extracting", "completed", "failed"]
    },
    "interactions": {
      "types": ["captcha"],
      "automatic_captcha_solving": false
    }
  }
}
```

`interactions.automatic_captcha_solving` is `true` only while the automatic CAPTCHA solver is active and has reported in the last 300 seconds.

Then read `GET /api/v1/categories` for valid search and download categories, and `GET /api/v1/sources` (the `sources` extension) for per-source search support.

## Endpoints

All paths are relative to the Quasarr base URL, for example `http://quasarr.invalid:8080`.

| Method | Path | Purpose | Success |
| --- | --- | --- | --- |
| `GET` | `/api/v1` (also `/api/v1/`) | Versions and capabilities | `200` |
| `GET` | `/api/v1/health` | Component health | `200` |
| `GET` | `/api/v1/categories` | Search and download categories | `200` |
| `GET` | `/api/v1/sources` | Configured sources and their search support (extension) | `200` |
| `GET` | `/api/v1/releases` | Search releases | `200` |
| `GET` | `/api/v1/releases/{release_id}` | Release details from its ID | `200` |
| `POST` | `/api/v1/downloads` | Grab a release (idempotent) | `201` or `200` |
| `GET` | `/api/v1/downloads` | List downloads | `200` or `304` |
| `DELETE` | `/api/v1/downloads?ids=…` | Remove several downloads | `200` or `207` |
| `GET` | `/api/v1/downloads/{id}` | One download | `200` |
| `DELETE` | `/api/v1/downloads/{id}` | Remove one download | `204` |
| `POST` | `/api/v1/downloads/{id}/retry` | Retry a failed download | `202` |

Any other path below `/api/v1` returns `404 not_found` in the JSON error format. A known path with an unsupported method returns `405 method_not_allowed`, with the supported methods in `details.allowed`: `PUT /api/v1/downloads` lists `DELETE`, `GET` and `POST`.

### `GET /api/v1/health`

Reports whether Quasarr can do its job. Always `200`; read `status`.

| `status` | Meaning |
| --- | --- |
| `ok` | The downloader is connected and at least one source works. |
| `degraded` | The downloader is connected, but no source works (all have issues, or none is configured). |
| `unavailable` | The downloader is not connected. Downloads cannot be created; lists show the last known state. |

```json
{
  "status": "ok",
  "checks": {
    "jdownloader": {"ok": true},
    "sources": {"ok": true, "configured": 4, "with_issues": ["xx"]},
    "movie_search_metadata": {"ok": true},
    "tv_search_metadata": {"ok": true},
    "automatic_captcha_solving": {"ok": true, "active": false}
  }
}
```

- `sources.ok` is `false` only when no configured source works. A single source with an issue is listed in `with_issues` but does not make Quasarr degraded.
- `movie_search_metadata` and `tv_search_metadata` are `ok` when Radarr or Sonarr is connected in Quasarr's settings. Quasarr needs them to resolve IMDb IDs for movie and TV searches. They do not change `status`; `categories[].search.available` shows which searches they limit.
- `automatic_captcha_solving.ok` is always `true`; `active` tells whether the solver runs.

### `GET /api/v1/categories`

```json
{
  "search": [
    {"id": 2000, "name": "Movies", "base_id": 2000, "search": {"imdb_id": true, "phrase": false, "recent": true, "available": true}},
    {"id": 5000, "name": "TV", "base_id": 5000, "search": {"imdb_id": true, "phrase": false, "recent": true, "available": true}},
    {"id": 5070, "name": "TV/Anime", "base_id": 5000, "search": {"imdb_id": true, "phrase": false, "recent": true, "available": true}},
    {"id": 7000, "name": "Books", "base_id": 7000, "search": {"imdb_id": false, "phrase": true, "recent": true, "available": true}}
  ],
  "download": ["docs", "movies", "music", "tv"]
}
```

- `search` lists only categories at least one configured source supports. Custom categories appear here too.
- `base_id` is the root category (`2000` movies, `3000` audio, `5000` TV, `6000` XXX, `7000` books).
- `search.imdb_id` is `true` for movie and TV bases; `search.phrase` is `true` for book and audio bases.
- `search.available` is `false` for movie or TV categories when Radarr or Sonarr is not connected in Quasarr. A search there returns `503 search_unavailable`.
- `download` lists download category names, sorted. Pass one as `download_category` when grabbing.

### `GET /api/v1/sources`

```json
{
  "items": [
    {
      "key": "xx",
      "language": "de",
      "categories": [2000, 5000],
      "search": {"imdb_id": true, "phrase": false, "absolute_episode": false, "air_date": true},
      "requires_login": false,
      "issue": null
    },
    {
      "key": "yy",
      "language": "en",
      "categories": [7000],
      "search": {"imdb_id": false, "phrase": true, "absolute_episode": false, "air_date": false},
      "requires_login": true,
      "issue": {"operation": "search", "since": "2024-01-01T09:00:00Z"}
    }
  ]
}
```

Source hostnames are never returned. `issue` is `null` when the source is healthy.

### `GET /api/v1/releases`

Searches configured sources.

| Parameter | Type | Notes |
| --- | --- | --- |
| `category` | int, list | **Required.** Search category IDs from `/categories`. |
| `imdb_id` | string | `tt` plus 5–12 digits. Movie and TV categories only. |
| `q` | string | Free-text phrase. Book and audio categories only. Not with `imdb_id`. |
| `season` | int ≥ 0 | Requires `imdb_id`. Alone it searches a season. |
| `episode` | int ≥ 0 | Requires `imdb_id` and `season`. |
| `absolute_episode` | int ≥ 1 | Requires `imdb_id`. Not with `season`, `episode` or `air_date`. |
| `air_date` | `YYYY-MM-DD` | Requires `imdb_id`. Not with `season` or `episode`. For daily shows. |
| `offset` | int ≥ 0 | Default `0`. |
| `limit` | int ≥ 1 | Default `100`, maximum `1000`. |

Without `imdb_id` and `q`, the search returns recent releases for the categories.

```sh
curl -H "X-Api-Key: $QUASARR_API_KEY" \
  "http://quasarr.invalid:8080/api/v1/releases?category=5000&imdb_id=tt0000001&season=1&episode=2"
```

```json
{
  "items": [
    {
      "id": "r1.Zm9vYmFyLXN5bnRoZXRpYy1yZWxlYXNlLWlk",
      "title": "Synthetic.Show.S01E02.German.1080p.WEB.x264-GRP",
      "source": {"key": "xx", "language": "de"},
      "category": {"id": 5000, "name": "TV"},
      "imdb_id": "tt0000001",
      "size_bytes": 1073741824,
      "published_at": "2024-01-01T10:00:00Z",
      "published_at_estimated": false,
      "download": {
        "client": "jdownloader",
        "archive_password_known": true,
        "interaction_known": false
      },
      "warnings": []
    }
  ],
  "offset": 0,
  "limit": 100,
  "has_more": false,
  "complete": true,
  "query": {"categories": [5000], "imdb_id": "tt0000001", "q": null, "season": 1, "episode": 2, "absolute_episode": null, "air_date": null}
}
```

- `has_more` is `true` when another page exists. There is no total count.
- `complete` is `false` when the search hit Quasarr's 60-second fan-out deadline. Results may be partial.
- `query` echoes the search as sent. `air_date` and `absolute_episode` appear as themselves; `season` and `episode` are `null` when one of them was used.
- Releases without a usable download reference are skipped.

Errors: `400 invalid_parameter`, `400 unknown_category`, `400 unsupported_search`, `503 search_unavailable`.

### `GET /api/v1/releases/{release_id}`

Rebuilds release details from the ID alone. No search runs and no server-side lookup happens.

```json
{
  "release": {
    "id": "r1.Zm9vYmFyLXN5bnRoZXRpYy1yZWxlYXNlLWlk",
    "title": "Synthetic.Show.S01E02.German.1080p.WEB.x264-GRP",
    "source": {"key": "xx", "language": "de"},
    "imdb_id": "tt0000001",
    "size_bytes": 1073741824,
    "download": {"client": "jdownloader", "archive_password_known": true, "interaction_known": false},
    "warnings": []
  }
}
```

The details response has no `category`, `published_at` or `published_at_estimated`: the ID does not carry them, on purpose. The same release can be found under several categories, and estimated dates are only stable once Quasarr has seen the release. Putting either into the ID would give one release several IDs, and Sonarr and Radarr match history and blocklist entries by ID. Keep these values from the search result.

Errors: `404 release_not_found`.

### `POST /api/v1/downloads`

Grabs a release and hands it to the downloader.

Request:

```json
{"release_id": "r1.Zm9vYmFyLXN5bnRoZXRpYy1yZWxlYXNlLWlk", "download_category": "tv"}
```

| Field | Required | Notes |
| --- | --- | --- |
| `release_id` | yes | From search or release details. |
| `download_category` | no | A name from `/categories` `download`. Default: derived from the client's `User-Agent` (`Radarr` → `movies`, `Sonarr` → `tv`, `Lidarr` → `music`, `Magazarr` → `docs`, anything else → `tv`). |

Send a meaningful `User-Agent` such as `Sonarr/4.0.0.0`. It selects the default category and is part of the download's identity (see [Idempotent grabs](#idempotent-grabs)).

Response `201 Created` (new download) or `200 OK` (same download already exists):

```json
{
  "download": {
    "id": "Quasarr_tv_0123456789abcdef0123456789abcdef",
    "title": "Synthetic.Show.S01E02.German.1080p.WEB.x264-GRP",
    "category": "tv",
    "state": "queued",
    "stage": "link_collection",
    "progress": {"total_bytes": null, "downloaded_bytes": null, "percent": null, "eta_seconds": null},
    "interaction_required": false,
    "interaction": null,
    "can_continue_automatically": true,
    "retryable": false,
    "import_ready": false,
    "output_path": null,
    "archive": null,
    "error": null,
    "release_id": "r1.Zm9vYmFyLXN5bnRoZXRpYy1yZWxlYXNlLWlk",
    "source": {"key": "xx"},
    "created_at": "2024-01-01T10:05:00Z"
  },
  "created": true
}
```

The `Location` header points at the download: `/api/v1/downloads/Quasarr_tv_0123456789abcdef0123456789abcdef`.

A grab that immediately needs a CAPTCHA returns `201` with `state: "awaiting_interaction"`. A grab whose links cannot be resolved returns `201` with `state: "failed"` and a structured `error`. Neither is an HTTP error.

Errors: `400 invalid_body`, `400 unknown_category`, `404 release_not_found`, `502 download_not_started`, `503 downloader_unavailable`, `503 removal_failed` (the previous download is still being removed), `503 browser_busy` (the browser had no room to open the release; nothing was stored, grab it again in a moment), `503 site_busy` (the site is limiting requests; nothing was stored, grab it again in a moment). If the downloader drops during a grab, delete or retry, Quasarr answers `503 downloader_unavailable` right away instead of waiting for it to reconnect.

### `GET /api/v1/downloads`

Lists Quasarr's downloads. Packages in JDownloader, Haul or pyLoad that Quasarr did not create are never listed.

| Parameter | Type | Notes |
| --- | --- | --- |
| `ids` | string, list | Only these download IDs. At most 200. Adds `missing_ids` to the response. |
| `state` | string, list | Only these states. Unknown states return `400 invalid_parameter`. |
| `category` | string, list | Only these download categories. |
| `offset` | int ≥ 0 | Default `0`. |
| `limit` | int ≥ 1 | Default `500`, maximum `1000`. |

```json
{
  "items": [ { "id": "Quasarr_tv_0123456789abcdef0123456789abcdef", "state": "downloading", "…": "…" } ],
  "total": 1,
  "offset": 0,
  "limit": 500,
  "downloader_connected": true,
  "missing_ids": ["Quasarr_tv_fedcba9876543210fedcba9876543210"]
}
```

- `total` counts matches after filtering, before paging.
- `downloader_connected` is `false` when Quasarr could not read a downloader in use for this answer. The list then shows the last state Quasarr read successfully, plus CAPTCHA and failed records from Quasarr's own database. Clients should keep their queue as it is and try again later instead of treating downloads as gone.
- `missing_ids` appears only when `ids` was sent. It lists requested IDs that matched no download, sorted.
- The response carries an `ETag`. See [conditional requests](#pagination-filtering-and-conditional-requests).

Errors: `400 invalid_parameter`, `400 too_many_ids`. Listing never returns `503 downloader_unavailable`: a lost downloader connection shows as `downloader_connected: false`.

### `GET /api/v1/downloads/{id}`

```json
{"download": { "id": "Quasarr_tv_0123456789abcdef0123456789abcdef", "state": "completed", "…": "…" }}
```

Errors: `404 download_not_found` (also for IDs that do not have Quasarr's package ID format). Like the list, it answers from the last known state while the downloader is unreachable.

### `DELETE /api/v1/downloads/{id}`

Removes the download from its downloader and Quasarr's records. Returns `204 No Content` with an empty body. With `delete_data=false`, the downloader keeps the downloaded files; by default (`true`) it deletes the files of that package only. pyLoad needs the script from Quasarr's help page to delete files; without it they stay. If the package is still in the downloader after the removal, Quasarr returns `503 removal_failed` instead of `404`. Haul and pyLoad cannot remove a package while they extract it. Quasarr remembers the removal and finishes it afterwards.

Errors: `404 download_not_found`, `503 downloader_unavailable`, `503 removal_failed`.

### `DELETE /api/v1/downloads?ids=…`

Removes up to 200 downloads in one request. Duplicate IDs are processed once. The response reports each ID in request order. It is `200` when every ID was removed and `207 Multi-Status` when at least one was not:

```json
{
  "results": [
    {"id": "Quasarr_tv_0123456789abcdef0123456789abcdef", "removed": true, "error": null},
    {"id": "Quasarr_movies_fedcba9876543210fedcba9876543210", "removed": false, "error": {"code": "download_not_found", "message": "Unknown download"}}
  ]
}
```

Errors for the whole request: `400 invalid_parameter` (no `ids`), `400 too_many_ids`, `503 downloader_unavailable`.

### `POST /api/v1/downloads/{id}/retry`

Retries a failed download. Quasarr removes the failed package and grabs the same release again with the same category and the same client identity. The download ID stays the same. The request body is ignored. If the new grab cannot start (`502`, `500`), the download stays `failed` and retryable with its previous error, so nothing is lost.

Response `202 Accepted`:

```json
{"download": { "id": "Quasarr_tv_0123456789abcdef0123456789abcdef", "state": "queued", "…": "…" }}
```

Only downloads with `retryable: true` can be retried: they are `failed` and were created through the native API.

Errors: `404 download_not_found`, `404 release_not_found` (the stored release ID no longer opens, see [Release IDs](#release-ids)), `409 not_retryable`, `502 download_not_started`, `503 browser_busy`, `503 site_busy`, `503 downloader_unavailable`.

## Release IDs

A release ID looks like `r1.<url-safe text>`.

- **Opaque.** Do not parse it. The `r1.` prefix is a format marker, not a contract.
- **Stable.** The same release always gets the same ID, across searches and restarts. Use it as a cache or deduplication key.
- **Self-contained.** Quasarr keeps no server-side table of IDs. An ID stays valid as long as this installation's configuration does.
- **Tamper-proof.** A modified or forged ID is rejected with `404 release_not_found`.
- **Tied to this installation.** An ID from another Quasarr installation, or from before the configuration was reset, is rejected the same way.
- **No secrets inside.** Clients cannot read the source URL or the archive password from an ID.

Treat release IDs as long strings. They are URL-safe and can be used in a path segment.

## Search-time and post-grab information

Search only knows what the source listing shows. Some facts become known only after a grab.

| Fact | At search time (release) | After the grab (download) |
| --- | --- | --- |
| Title | `title`, untouched | `title` (the original release title for native grabs) |
| Size | `size_bytes`, `null` if unknown | `progress.total_bytes` once the downloader knows it |
| Publish date | `published_at`, estimated when the source has none | — |
| CAPTCHA needed | unknown: `download.interaction_known` is always `false` | `interaction` |
| Hosters and link protection | unknown | `interaction.mirrors`, `interaction.link_protections` |
| Archive password | only whether one is known: `download.archive_password_known` | never exposed |
| File location | unknown | `output_path` |

Release `warnings`:

| Warning | Meaning |
| --- | --- |
| `size_unknown` | `size_bytes` is `null`. |
| `published_at_estimated` | The source gave no exact date. `published_at` is Quasarr's estimate, and `published_at_estimated` is `true`. |

New warnings can appear. Ignore ones you do not know.

## Download state machine

Each download has a `state` (what the client should do) and a `stage` (where it is in the pipeline).

| `state` | `stage` | Meaning | `can_continue_automatically` |
| --- | --- | --- | --- |
| `awaiting_interaction` | `link_decryption` | Links are protected by a CAPTCHA. See `interaction`. | `true` only if `interaction.automatic_solving` is `active` |
| `queued` | `link_collection` | Links are in JDownloader's link grabber, or Haul or pyLoad is checking them. | `true` |
| `downloading` | `downloading` | The downloader is downloading. | `true` |
| `paused` | `downloading` | Paused in Haul or pyLoad, or JDownloader reports no ETA (stopped or paused). | `false` |
| `extracting` | `extraction` | All bytes are loaded; the package is not finished yet. | `true` |
| `completed` | `done` | Finished. Import when `import_ready` is `true`. | `false` |
| `failed` | `link_resolution` | Quasarr could not resolve usable links. `error.code` is `link_resolution_failed`. | `false` |
| `failed` | `link_collection` or `downloading` | The downloader reported an error. `error.code` is `download_failed`. | `false` |

```mermaid
stateDiagram-v2
    [*] --> awaiting_interaction: grab, links need a CAPTCHA
    [*] --> queued: grab, links usable
    [*] --> failed: grab, no usable links

    awaiting_interaction --> queued: CAPTCHA solved (browser or automatic)
    awaiting_interaction --> failed: links cannot be decrypted

    queued --> downloading: downloader starts
    queued --> failed: link grabber error

    downloading --> paused: no ETA
    paused --> downloading: resumed
    downloading --> extracting: all bytes loaded
    downloading --> failed: download error
    extracting --> completed: package finished
    downloading --> completed: package finished
    extracting --> failed: error

    failed --> queued: POST /retry
    failed --> awaiting_interaction: POST /retry
    failed --> failed: POST /retry, still no links

    completed --> [*]: DELETE after import
    failed --> [*]: DELETE
```

Notes:

- A retry keeps the download ID. Its next state depends on the new grab, exactly like a first grab.
- States come from the current package snapshot. A client that polls slowly can miss short states such as `extracting`.
- `retryable` is `true` only for `failed` downloads created through the native API. Downloads grabbed through the SABnzbd API have no stored release and cannot be retried here.

Download fields:

| Field | Notes |
| --- | --- |
| `id` | Quasarr package ID, `Quasarr_<category>_<32 hex>`. Same ID the SABnzbd API reports as `nzo_id`. |
| `title` | Original release title for native grabs; otherwise the package name. |
| `category` | Download category, read from the ID. |
| `progress` | `total_bytes`, `downloaded_bytes`, `percent` (one decimal), `eta_seconds`. Each is `null` when unknown. |
| `interaction_required`, `interaction` | See [CAPTCHA and interaction handling](#captcha-and-interaction-handling). |
| `import_ready` | `true` when `completed` and `output_path` is known. |
| `output_path` | The download's target folder. It is known from the moment the downloader starts the download, like the storage path of a SABnzbd queue item. `null` when `failed` or unknown. Import only when `import_ready` is `true`. |
| `archive` | `{is_archive, extracted}` once JDownloader is downloading; otherwise `null`. |
| `error` | `{code, message}` when `failed`; otherwise `null`. |
| `release_id`, `source`, `created_at` | Set for native grabs; `null` for downloads created through the SABnzbd API. |

## CAPTCHA and interaction handling

A pending CAPTCHA is **not a failure**. The download is `awaiting_interaction`, `error` is `null`, and `retryable` is `false`. Do not blocklist the release and do not retry it.

```json
{
  "state": "awaiting_interaction",
  "stage": "link_decryption",
  "interaction_required": true,
  "interaction": {
    "type": "captcha",
    "url": "http://quasarr.invalid:8080/captcha?package_id=Quasarr_tv_0123456789abcdef0123456789abcdef",
    "automatic_solving": "unavailable",
    "link_protections": ["filecrypt"],
    "mirrors": ["hoster-a", "hoster-b"]
  },
  "can_continue_automatically": false
}
```

| Field | Meaning |
| --- | --- |
| `type` | `captcha`. New types can appear. |
| `url` | Page where a person solves the CAPTCHA. Built from Quasarr's external address, or its internal address if none is set. |
| `automatic_solving` | `active`: the automatic solver is running and will try. `unavailable`: no active solver; a person must solve it. `exhausted`: automatic solving gave up on this download; a person must solve it. |
| `link_protections` | Detected link protection services. |
| `mirrors` | Hosters the links point to, lowercase. |

Client behavior:

1. Show the user that the download waits for a CAPTCHA. Link to `interaction.url`.
2. When `automatic_solving` is `active`, waiting is enough.
3. Keep polling. After the CAPTCHA is solved, the download moves to `queued`.
4. If decryption fails for good, the download moves to `failed`. Then retry or remove it.

Manual CAPTCHAs are solved in the browser with Tampermonkey and the Quasarr userscript.

## Pagination, filtering and conditional requests

**Releases.** Page with `offset` and `limit`. Stop when `has_more` is `false`.

**Downloads.** Page with `offset` and `limit`. Use `total` for the number of matches. Filter with `ids`, `state` and `category`. Filters combine with AND; values inside one filter combine with OR.

**Batch reads.** Poll a known set of downloads with `GET /api/v1/downloads?ids=a,b,c`. One request answers for all of them, and `missing_ids` tells which ones are gone.

**Conditional requests.** `GET /api/v1/downloads` returns a strong `ETag` computed from the response body. Send it back in `If-None-Match`:

```sh
curl -i -H "X-Api-Key: $QUASARR_API_KEY" \
  -H 'If-None-Match: "0123456789abcdef0123456789abcdef"' \
  http://quasarr.invalid:8080/api/v1/downloads
```

If nothing changed, the answer is `304 Not Modified` with no body. The ETag depends on the query parameters, so keep them identical between polls. `If-None-Match` accepts a list of tags, weak tags (`W/"…"`) and `*`.

## Idempotent grabs

`POST /api/v1/downloads` is safe to repeat.

- The download ID is derived from the release, the client type (from `User-Agent`) and the download category.
- If that download already exists, Quasarr does not grab again. It answers `200 OK` with `"created": false` and the existing download.
- A new download answers `201 Created` with `"created": true`.
- Both carry a `Location` header for the download.
- Concurrent grabs of the same release are serialized, so only one download is created.
- JDownloader can take a few minutes to collect the links. Until it shows the package, the download is listed as `queued`, and removing it answers `503 removal_failed`.

A different `download_category` or a different client type makes a different download.

## Errors

Every error from `/api/v1` uses one envelope:

```json
{
  "error": {
    "code": "invalid_parameter",
    "message": "'imdb_id' must look like tt1234567",
    "details": {"field": "imdb_id"}
  }
}
```

`details` is optional. `message` is for humans; branch on `code`. Internal errors never include stack traces.

| HTTP | `code` | When |
| --- | --- | --- |
| 400 | `invalid_parameter` | A query parameter is missing, malformed or in a forbidden combination. `details.field` names it when one field is at fault. |
| 400 | `invalid_body` | The body is not a JSON object, or `release_id` is missing. |
| 400 | `unknown_category` | Unknown search category or download category. |
| 400 | `unsupported_search` | `imdb_id` outside movie/TV, or `q` outside book/audio categories. |
| 400 | `too_many_ids` | More than 200 `ids`. |
| 400 | `invalid_request` | Malformed request rejected before reaching an endpoint. |
| 401 | `unauthorized` | No API key. |
| 401 | `api_key_in_query` | The API key was sent as an `apikey` query or form parameter. Send it in a header. |
| 403 | `forbidden` | Wrong API key. |
| 404 | `not_found` | Unknown endpoint. |
| 404 | `release_not_found` | Release ID is invalid, tampered, foreign or no longer valid. |
| 404 | `download_not_found` | No such Quasarr download. |
| 405 | `method_not_allowed` | Unsupported method on a known path. `details.allowed` lists the supported methods. |
| 409 | `not_retryable` | Retry of a download that is not `failed`, or was not created through the native API. |
| 500 | `internal_error` | Unexpected error. Details are in the Quasarr log. |
| 502 | `download_not_started` | Quasarr could not create a package for the release. |
| 503 | `search_unavailable` | Movie or TV search while Radarr or Sonarr is not connected in Quasarr. `details.category` names the category. |
| 503 | `downloader_unavailable` | The downloader is not connected. |

Per-item errors in batch delete and the `error` field of a download use the same `{code, message}` shape. Download error codes are `link_resolution_failed` and `download_failed`.

## Security notes

The native API never exposes:

- the API key,
- source hostnames or source URLs (sources appear only as short keys),
- archive passwords (only `archive_password_known`),
- protected crypter links (only the protection service name and hoster names),
- JDownloader, Haul or pyLoad packages that Quasarr did not create,
- stack traces or internal exception text for unexpected errors.

Release IDs are sealed, so clients cannot read or change what is inside. Every `/api/v1` path, including unknown ones, requires the API key. Use HTTPS or a trusted network when Quasarr is reachable from outside: the API key travels in a header on every request.

`output_path` shows the downloader's folder so that the client can import. Treat it as sensitive if paths reveal anything about your system.

## Efficiency notes

- **One request per grab.** `POST /downloads` replaces the legacy NZB download and upload round trip.
- **Snapshot sharing.** Reading downloads asks JDownloader for its link grabber and download lists, or Haul or pyLoad for its packages. Native requests within 2 seconds share one snapshot, so Sonarr and Radarr polling at the same time cause one round trip. pyLoad only allows 100 requests per minute, so its state can be up to 10 seconds old. Grabs, removals and retries invalidate the snapshot, and grab deduplication and retry always read fresh data.
- **Same side effects as the legacy queue.** Building the snapshot also runs the usual queue-refresh tasks, such as auto-starting Quasarr packages in the link grabber.
- **Conditional polling.** Use `If-None-Match` to skip unchanged download lists.
- **Batch reads and deletes.** Use `ids` instead of one request per download.
- **No server-side release table.** Release IDs carry their own data, so searches do not grow storage. Quasarr stores one small origin record per native grab. It is removed with the download, and records of downloads removed elsewhere (SABnzbd API, web UI, JDownloader) are cleaned up once they are gone.
- **Shared search.** Multi-category searches use the same search fan-out and cache as the Newznab API.
- **Downloader outages.** If a downloader cannot be read, download lists answer from the last state Quasarr read and set `downloader_connected: false`. Queue cleanup and auto-start are skipped for that read, so nothing is removed because of an outage. Grabs, removals and retries still return `503 downloader_unavailable`. This applies to `/api/v1` only: the legacy API at `/api` keeps its original behavior and waits for JDownloader when that is the only downloader. Next to Haul or pyLoad, no downloader blocks another: grabs need the selected one, removals only the one holding the download.

### Measured comparison

Measured with `tests/native_api_e2e.py measure`: the real Quasarr app on localhost, a simulated JDownloader and synthetic sources. Latency is the local median, varies between runs (the concurrent native poll measured between 19 and 76 ms across runs) and says nothing about real sources. "JD calls" counts calls to the simulated JDownloader.

| Scenario | Requests | Bytes | Latency (ms) | JD calls |
| --- | --- | --- | --- | --- |
| Search, legacy | 1 | 3238 | 1.1 | 0 |
| Search, native | 1 | 1393 | 5.2 | 0 |
| Grab, legacy | 2 | 264 | 14.0 | 9 |
| Grab, native | 1 | 759 | 29.1 | 7 |
| Repeat grab, native | 1 | 828 | 7.1 | 7 |
| Queue poll, legacy (queue + history) | 2 | 1028 | 24.2 | 14 |
| Queue poll, native | 1 | 1772 | 17.9 | 6 |
| Queue poll, native, unchanged (`304`) | 1 | 0 | 3.1 | 0 |
| Sonarr and Radarr polling together, legacy | 4 | 2056 | 26.8 | 28 |
| Sonarr and Radarr polling together, native | 2 | 1855 | 66.6 | 6 |

Run it yourself with `uv run python -X utf8 tests/native_api_e2e.py measure`, or start a test server for Sonarr or Radarr with `uv run python -X utf8 tests/native_api_e2e.py serve --port 18080 --data <empty folder>`.

## Migration from Newznab and SABnzbd

The native integration for Sonarr and Radarr is **not released upstream yet** (see [Sonarr and Radarr support](#sonarr-and-radarr-support)). Until it is, keep the legacy setup. These steps apply once a Sonarr or Radarr release ships the DDL API indexer and download client.

1. **Keep the legacy entries while you switch.** Both APIs see the same downloads.
2. **Add the DDL API indexer.** Pick the Quasarr preset, enter the Quasarr base URL (for example `http://quasarr.invalid:8080`) and the same API key. Keep the API path at `/api/v1`.
3. **Add the DDL API download client.** Use the same URL, API path and key. Map the same download category as before (`tv` for Sonarr, `movies` for Radarr).
4. **Check health.** `GET /api/v1/health` should report `ok`, or `degraded` only for known source issues.
5. **Disable, then remove, the Newznab indexer and SABnzbd download client** for Quasarr in that application.
6. **Let in-flight downloads finish.** Downloads grabbed through SABnzbd appear in the native list with the same IDs, but they have no `release_id` and cannot be retried natively.

What changes for you:

| Legacy | Native |
| --- | --- |
| Title prefix `🆇🆇 …` | `source.key` field, plain `title` |
| Queue prefix `🔒 …` | `state: awaiting_interaction` and `interaction` |
| NZB download and upload per grab | One `POST /api/v1/downloads` |
| Guessed size and date | Size `null` when unknown; date estimated and flagged with `published_at_estimated` |
| Failed download | `failed` with `error.code`; `POST /retry` when `retryable` |

Lidarr, Magazarr and other clients keep using the legacy APIs unless they add native support.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `401 unauthorized` | No API key sent. | Send `X-Api-Key`. |
| `401 api_key_in_query` | The key was sent in the URL. | Send `X-Api-Key` instead. |
| `403 forbidden` | Wrong or regenerated key. | Copy the key from **Settings → Arr connection**. |
| `503 downloader_unavailable` | Quasarr is not connected to the downloader. | Check it under **Settings → Downloader**. `ok` of the selected downloader in `health.checks` (`jdownloader`, `haul` or `pyload`) must be `true`. |
| `503 search_unavailable` | Movie or TV search without Radarr or Sonarr connected in Quasarr. | Connect it in Quasarr's settings. Check `categories[].search.available`. |
| `400 unsupported_search` | `imdb_id` on book/audio, or `q` on movie/TV. | Pick matching categories, or search without a query for recent releases. |
| `404 release_not_found` on a saved ID | Quasarr's configuration was reset or the ID is from another installation. | Search again for a fresh ID. |
| `complete: false` | Some sources did not answer within 60 seconds. | Retry later; check `GET /api/v1/sources` for issues. |
| Download stays `awaiting_interaction` | CAPTCHA not solved, `automatic_solving` is `unavailable` or `exhausted`. | Open `interaction.url` and solve it. |
| `409 not_retryable` | Download is not `failed`, or was grabbed through SABnzbd. | Wait for a final state, or grab the release again. |
| `health.status` is `degraded` | No configured source works. | Read `checks.sources.with_issues` and `GET /api/v1/sources`. |
| Download `paused` | JDownloader reports no ETA. | Check JDownloader; resume downloads there. |
| `304` never returned | Query parameters changed between polls, or the list changed. | Send identical parameters and the latest `ETag`. |
