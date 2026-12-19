# DDL API v1

The DDL API is an open JSON API for direct download (DDL) servers: programs that search release sites, resolve the links to files on file hosters and download those files over HTTP. It lets media managers such as Sonarr and Radarr search, grab and track releases from any such server, the way Newznab and SABnzbd do for Usenet.

The machine-readable contract is [`ddl-api.openapi.yaml`](ddl-api.openapi.yaml) (OpenAPI 3.1). Quasarr is the first server that implements it; see [Quasarr native API](native-api.md).

The key words "must", "should" and "may" are used as in RFC 2119.

## Contents

- [Model](#model)
- [Base URL and authentication](#base-url-and-authentication)
- [Versioning and compatibility](#versioning-and-compatibility)
- [Conventions](#conventions)
- [Discovery](#discovery)
- [Endpoints](#endpoints)
- [Releases](#releases)
- [Downloads](#downloads)
- [Download states](#download-states)
- [Interactions](#interactions)
- [Idempotent grabs](#idempotent-grabs)
- [Polling](#polling)
- [Errors](#errors)
- [Extensions](#extensions)
- [Security requirements](#security-requirements)
- [Implementing a server](#implementing-a-server)
- [Implementing a client](#implementing-a-client)

## Model

| Concept | Meaning |
| --- | --- |
| **Release** | Something a search found, with an untouched title and an opaque, stable `id`. |
| **Download** | A grabbed release on its way to the server's download folder, with an explicit `state`. |
| **Interaction** | Something a person must do before a download can continue, such as solving a CAPTCHA. It is a state, not an error. |
| **Category** | Search categories use Newznab numbers (`2000` movies, `5000` TV, …). Download categories are names such as `tv` or `movies`. |

## Base URL and authentication

All paths in this document are relative to the server's **API base URL**, which the server documents. Example: `http://ddl.invalid:8080/api/v1`. Servers should use `/api/v1` as their base path so clients can ship it as the default.

Every request must carry the server's API key in the `X-Api-Key` header. Servers should also accept `Authorization: Bearer <key>`. Servers must refuse a key in the URL (an `apikey` query or form parameter) with `401 api_key_in_query`, because URLs end up in logs.

| Situation | Status | `error.code` |
| --- | --- | --- |
| No key | `401` | `unauthorized` |
| Wrong key | `403` | `forbidden` |

Unknown paths below the base URL also require the key. Responses never contain the key.

## Versioning and compatibility

- This is version 1. Every response carries `X-DDL-API-Version` with the full version (`1.0.0`), and `GET /` reports it as `api_version`.
- A breaking change gets a new major version and a new base URL.
- Within version 1, new fields, endpoints, download states, stages, warnings, interaction types, error codes and capabilities can appear.

Clients must:

- ignore unknown fields;
- treat an unknown `state` as "in progress, not importable" and an unknown `stage` as text;
- treat an unknown warning, `interaction.type` or `error.code` as informational and fall back on the HTTP status;
- read `capabilities` instead of assuming optional features.

## Conventions

- JSON only: `application/json; charset=utf-8`. Request bodies are JSON objects.
- Timestamps are ISO 8601 in UTC with `Z`. Sizes are integer bytes.
- `null` means unknown. Servers must not guess values.
- List parameters accept repeated parameters, comma-separated values, or both.
- `offset` and `limit` outside their range are clamped. Other invalid parameters return `400 invalid_parameter`.

## Discovery

`GET /` identifies the API and the server and lists what the server supports:

```json
{
  "api": "ddl",
  "api_version": "1.0.0",
  "server": {"name": "Example DDL server", "version": "1.2.3"},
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
    "interactions": {"types": ["captcha"], "automatic_captcha_solving": false}
  },
  "extensions": []
}
```

- `api` is always `ddl`. Clients should check it and the major version before use.
- `server.name` and `server.version` are free text for display and logs.
- `extensions` lists the [extensions](#extensions) the server offers.

`GET /health` reports whether the server can work right now. It always answers `200`:

```json
{"status": "ok", "checks": {"downloader": {"ok": true}}}
```

| `status` | Meaning |
| --- | --- |
| `ok` | Searching and downloading work. |
| `degraded` | The server works, but some part does not (for example no release site answers). |
| `unavailable` | Downloads cannot be created right now. Lists still answer from the last known state. |

`checks` is a map of named checks, each with at least `ok`. The names are server-defined.

`GET /categories` lists search categories (with what each supports) and download category names:

```json
{
  "search": [
    {"id": 5000, "name": "TV", "base_id": 5000, "search": {"imdb_id": true, "phrase": false, "recent": true, "available": true}}
  ],
  "download": ["movies", "tv"]
}
```

`search.available` is `false` when the server cannot search that category right now. A search there returns `503 search_unavailable`.

## Endpoints

| Method | Path | Purpose | Success |
| --- | --- | --- | --- |
| `GET` | `/` | API, server and capabilities | `200` |
| `GET` | `/health` | Health | `200` |
| `GET` | `/categories` | Search and download categories | `200` |
| `GET` | `/releases` | Search releases | `200` |
| `GET` | `/releases/{release_id}` | Release details from its ID | `200` |
| `POST` | `/downloads` | Grab a release (idempotent) | `201` or `200` |
| `GET` | `/downloads` | List downloads | `200` or `304` |
| `DELETE` | `/downloads?ids=…` | Remove several downloads | `200` or `207` |
| `GET` | `/downloads/{id}` | One download | `200` |
| `DELETE` | `/downloads/{id}` | Remove one download | `204` |
| `POST` | `/downloads/{id}/retry` | Retry a failed download | `202` |

A known path with an unsupported method returns `405 method_not_allowed` with `details.allowed`. Unknown paths return `404 not_found`. Optional endpoints are announced in `capabilities`; a server that does not offer one answers `404 not_found`.

## Releases

`GET /releases` searches. Without `imdb_id` and `q` it returns recent releases for the categories (used for RSS-style polling).

| Parameter | Notes |
| --- | --- |
| `category` | **Required.** Search category IDs. |
| `imdb_id` | `tt` plus 5–12 digits. Movie and TV categories. |
| `q` | Free-text phrase. Book and audio categories. Not with `imdb_id`. |
| `season`, `episode` | Require `imdb_id`; `episode` requires `season`. |
| `absolute_episode` | Requires `imdb_id`. Not with `season`, `episode` or `air_date`. |
| `air_date` | `YYYY-MM-DD`. Requires `imdb_id`. Not with `season` or `episode`. |
| `offset`, `limit` | Paging. `has_more` tells whether another page exists. |

```json
{
  "items": [
    {
      "id": "c3ludGhldGljLXJlbGVhc2UtaWQ",
      "title": "Synthetic.Show.S01E02.German.1080p.WEB.x264-GRP",
      "source": {"key": "xx", "language": "de"},
      "category": {"id": 5000, "name": "TV"},
      "imdb_id": "tt0000001",
      "size_bytes": 1073741824,
      "published_at": "2024-01-01T10:00:00Z",
      "published_at_estimated": false,
      "download": {"client": "example-downloader", "archive_password_known": true, "interaction_known": false},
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

- `title` is the release name as the site published it. Servers may normalize separators and whitespace, but must not add prefixes or status text.
- `published_at` is always present in search results. When the site gives no date, the server uses its own stable estimate (the same value on every search) and sets `published_at_estimated`. Clients use the date to recognize a release again, for example in a blocklist.
- `source` names the release site by a short key, never by hostname. It may be `null`.
- `complete` is `false` when the server stopped waiting for slow sites; results may be partial.
- Warnings: `size_unknown`, `published_at_estimated`. New ones can appear.

Release IDs:

- **Opaque.** Clients must not parse them. They are URL-safe and fit in a path segment.
- **Stable.** The same release gets the same ID across searches and restarts. Clients may use it to deduplicate, and to match history and blocklist entries.
- **Local to the server.** An ID is valid only on the server that returned it. Any other server answers `404 release_not_found`. A client that talks to more than one server must send each release to the server it came from.
- **Safe.** IDs must not reveal secrets such as site URLs or archive passwords, and servers must reject forged or modified IDs with `404 release_not_found`.

`GET /releases/{release_id}` returns the release from its ID alone (`{"release": {…}}`). It may lack search-only fields such as `category` and `published_at`.

## Downloads

`POST /downloads` grabs a release:

```json
{"release_id": "c3ludGhldGljLXJlbGVhc2UtaWQ", "download_category": "tv"}
```

`download_category` is optional. Clients should send a `User-Agent` that names them (for example `Sonarr/4.0.0.0`); servers may use it to pick a default category and as part of the download's identity.

The answer is `201` with `{"download": {…}, "created": true}` for a new download, or `200` with `"created": false` when the same download already exists. Both carry a `Location` header. A grab that needs a CAPTCHA or whose links cannot be resolved is still a successful `201`; the download's `state` says what happened.

A download:

```json
{
  "id": "d-0123456789abcdef",
  "title": "Synthetic.Show.S01E02.German.1080p.WEB.x264-GRP",
  "category": "tv",
  "state": "downloading",
  "stage": "downloading",
  "progress": {"total_bytes": 1000, "downloaded_bytes": 500, "percent": 50.0, "eta_seconds": 30},
  "interaction_required": false,
  "interaction": null,
  "can_continue_automatically": true,
  "retryable": false,
  "import_ready": false,
  "output_path": "/downloads/Synthetic.Show",
  "archive": {"is_archive": false, "extracted": false},
  "error": null,
  "release_id": "c3ludGhldGljLXJlbGVhc2UtaWQ",
  "source": {"key": "xx"},
  "created_at": "2024-01-01T10:05:00Z"
}
```

- `id` is opaque and unique on the server, and stays the same for the life of the download. Servers should make IDs unlikely to collide with other servers' IDs, for example by including a server-specific prefix.
- `interaction.url`, when present, is an absolute URL.
- `import_ready` is `true` only when `state` is `completed` and `output_path` is the finished folder. Clients import only then.
- `error` is `{code, message}` when `failed`. Codes include `link_resolution_failed` and `download_failed`.
- `retryable` downloads can be retried with `POST /downloads/{id}/retry`, which keeps the ID.

`GET /downloads` lists downloads with `total`, `offset`, `limit`, `items` and `downloader_connected` (always present). Filters: `ids` (at most 200, adds `missing_ids`), `state`, `category`. When `downloader_connected` is `false`, the server could not read its downloader and the items are the last known state. Clients must keep their queue as it is then, not treat downloads as gone. Pages are read with `offset` and `limit`; the list is not a snapshot, so a download may appear twice or move between pages while it changes. Clients deduplicate by `id`.

`DELETE /downloads/{id}` returns `204`. The optional `delete_data` parameter (`true` by default) says whether the server also deletes the download's files. The server deletes only files it downloaded for that download, never a shared folder. Clients must not delete `output_path` themselves. `404 download_not_found` means the download is already gone. If it still exists after a failed removal, the server returns `503 removal_failed` and the client should try again later. `DELETE /downloads?ids=…` returns per-ID `results` with `200`, or `207` when at least one ID was not removed.

## Download states

| `state` | Meaning | Client action |
| --- | --- | --- |
| `awaiting_interaction` | A person must act. See `interaction`. | Show it; keep polling. Never fail or blocklist for it. |
| `queued` | Links are known; the download has not started. | Wait. |
| `downloading` | Bytes are arriving. | Show progress. |
| `paused` | Started, but not progressing. | Show as paused. |
| `extracting` | All bytes are loaded; archives are being extracted. | Wait. |
| `completed` | Finished. | Import when `import_ready`. |
| `failed` | Cannot finish. See `error`. | Fail the download; retry if `retryable`. |

`stage` adds detail (`link_decryption`, `link_resolution`, `link_collection`, `downloading`, `extraction`, `done`) and is for display only.

## Interactions

```json
{
  "state": "awaiting_interaction",
  "interaction_required": true,
  "interaction": {
    "type": "captcha",
    "url": "http://ddl.invalid:8080/captcha?id=d-0123456789abcdef",
    "automatic_solving": "unavailable",
    "link_protections": ["example-protector"],
    "mirrors": ["hoster-a"]
  },
  "can_continue_automatically": false
}
```

- `url` is a page where a person completes the interaction.
- `automatic_solving`: `active` (the server is trying), `unavailable` or `exhausted` (a person must act).
- After the interaction, the download moves on to `queued`, or to `failed` if it cannot continue.

## Idempotent grabs

`POST /downloads` is safe to repeat. Repeating the same grab (same release, the same kind of client as named in `User-Agent`, and the same download category) while that download still exists must return the existing download with `200` and `"created": false`. After it was removed, grabbing again creates a new download. Concurrent identical grabs must create one download.

## Polling

- Read several known downloads at once with `GET /downloads?ids=a,b,c`.
- Poll at most every few seconds; once a minute is enough for most clients.
- `GET /downloads` carries an `ETag`. Sending it back in `If-None-Match` returns `304 Not Modified` when nothing changed (if `conditional_requests` is supported).

## Errors

Every error uses one envelope:

```json
{"error": {"code": "invalid_parameter", "message": "'imdb_id' must look like tt1234567", "details": {"field": "imdb_id"}}}
```

Branch on `code`, not on `message`.

| HTTP | `code` | When |
| --- | --- | --- |
| 400 | `invalid_parameter`, `invalid_body`, `invalid_request` | Malformed request. |
| 400 | `unknown_category` | Unknown search or download category. |
| 400 | `unsupported_search` | Search type the category does not support. |
| 400 | `too_many_ids` | More than 200 `ids`. |
| 401 | `unauthorized`, `api_key_in_query` | No key, or key in the URL. |
| 403 | `forbidden` | Wrong key. |
| 404 | `not_found` | Unknown endpoint. |
| 404 | `release_not_found` | Invalid, foreign or expired release ID. |
| 404 | `download_not_found` | Unknown download. |
| 405 | `method_not_allowed` | Unsupported method; see `details.allowed`. |
| 409 | `not_retryable` | Retry of a download that cannot be retried. |
| 500 | `internal_error` | Unexpected error. No stack traces. |
| 502 | `download_not_started` | The server could not start the download. |
| 503 | `search_unavailable` | The category cannot be searched right now. |
| 503 | `downloader_unavailable` | The server's downloader is not reachable. |
| 503 | `removal_failed` | The download still exists after a removal attempt. |

Clients should treat `5xx`, `429` and timeouts as temporary: keep the last known state and try again later.

## Extensions

Servers may offer more than this spec. Each extension has a name, is listed in `GET /` `extensions`, and lives under its own path. Clients must work without any extension.

| Name | Path | Purpose |
| --- | --- | --- |
| `sources` | `GET /sources` | The release sites the server searches, by short key, with what each supports and current issues. |

`GET /sources` answers `{"items": [{"key", "language", "categories", "search", "requires_login", "issue"}]}`. Keys are the same short keys as `release.source.key`; hostnames are never returned.

## Security requirements

Servers must never return the API key, site hostnames or URLs, archive passwords, protected links, or internal error details. Release IDs must be tamper-proof. The API key grants full access (search, grab and remove), so servers should be reached over HTTPS or a trusted network.

## Implementing a server

1. Serve the endpoints above under one base URL and document it.
2. Return `api: "ddl"`, `api_version` and `X-DDL-API-Version` on every response.
3. Keep titles as published, report unknown values as `null` and estimate only `published_at`, flagged as estimated.
4. Make release IDs opaque, stable, local and tamper-proof.
5. Report a pending CAPTCHA as `awaiting_interaction`, never as `failed`.

## Implementing a client

1. Read `GET /` and check `api` and the major version.
2. Read `/categories` before searching.
3. Grab by `release_id` on the same server that returned it, and remove with `delete_data` instead of deleting files yourself.
4. Poll `GET /downloads`, preferably with `ids` and `If-None-Match`.
5. Import only when `import_ready` is `true`. Do not fail or blocklist `awaiting_interaction`.
