# Downloader backends for Quasarr

Quasarr sends downloads to JDownloader or Haul. Both are full providers: the user picks one in the setup wizard or under **Settings → Downloader** and can switch at any time. There is no feature flag, no preferred provider and no automatic rerouting between them.

Quasarr finds releases, handles protected links, applies the mirror policy and presents queue and history through its SABnzbd-compatible API. A backend accepts links, reports progress and extraction, and removes jobs with their files.

## Selection

| State | Behavior |
| --- | --- |
| New installation | Nothing is preselected. The wizard requires a choice and only asks for that provider's connection. |
| Update from a version without the choice | `migrate_downloader_selection` records `jdownloader` once at startup when a JDownloader device is configured. Credentials, device and running jobs stay as they are and no setup page appears. |
| Missing or invalid selection | No provider is assumed. Submissions report `unavailable` and startup shows the wizard. |
| Switching | Applies to new downloads. Running jobs stay with the provider that started them, stay visible and can still be deleted. |

`/settings/jdownloader` redirects to `/settings/downloader` for saved links.

| Interface | Guarantee |
| --- | --- |
| `POST /api/downloader/settings` | Needs the Quasarr API key. Takes `backend` and, for Haul, `url`, `token` and `import_root`. `activate: false` updates the saved connection without switching. A rejected candidate leaves the old selection intact. |
| `GET /api/downloader/status` | Needs the Quasarr API key. Returns `selected` and a `backends` object with configured, reachable, ready and reason. Never credentials. |
| SABnzbd and package routes | Same IDs, categories, order and slot shapes for both providers. |

## Backend contract

The [protocol](quasarr/downloads/backends/contract.py) and [resolver](quasarr/downloads/backends/__init__.py) keep provider payloads private. Both backends use the [shared slot formatters](quasarr/downloads/packages/presentation.py).

| Operation | Contract |
| --- | --- |
| `submit(request)` | Accepts one release: package ID, title, ordered URLs, download password, archive password. Returns `accepted`, `rejected`, `unavailable` or `unknown` with a safe reason. An `unknown` outcome counts as owned and is never sent again. |
| `snapshot(advance=True)` | Reports progress and outcomes. `advance=True` also starts staged packages. `advance=False` never changes anything. An unavailable provider is reported as such, not as an empty queue. `records` carries the same jobs for the DDL API at `/api/v1`, or their last known state. With JDownloader alone, the SABnzbd-compatible API waits for JDownloader. |
| `remove(package_id, delete_files=True)` | Removes exactly the identified job. Reports success only once removal is confirmed and can be repeated. Haul remembers a removal it cannot do yet, and polling finishes it. |
| `health()` | Returns configured, reachable and ready with a redacted reason. |

Both providers get the same request. A release that has separate passwords for its links and its archives passes both on.

## How a download runs

| Step | JDownloader | Haul |
| --- | --- | --- |
| Stage | Linkgrabber | Linksammler (`POST /api/links` with `start: false`) |
| Check links | JDownloader's availability check | Haul's folder expansion and link check |
| Pick a mirror | Dead mirrors are removed when another one is complete | One complete hoster is kept, the other links are deleted |
| Start | Move to the download list | `POST /api/packages/{id}/start` |
| Finish | Extraction reported by JDownloader | `extract` is `done`, or no archives, and the files are in the job folder |

### Mirror choice in Haul

Haul requires every link in a package, so redundant mirrors must go before the start. Quasarr decides from the names and availability Haul resolved, never from the shape of a URL.

- Links are grouped by hoster. Parts from different hosters are never combined, because different uploads need not fit together.
- A hoster is skipped when a needed link is offline, when archive volumes have a gap, or when another hoster shows that files are missing.
- A second upload of the same file on one hoster is dropped.
- Fully checked hosters go before unchecked ones. Otherwise the submission order decides, which follows the category's mirror order.
- Some hosters have no link check. After 120 seconds their links count as unchecked and can start. Folder expansion has no such limit.
- If no hoster is complete, the release fails, so the app can grab another one.

Deleting links and starting run under the lock that removal uses. The remaining links are read back before the start. An interrupted attempt repeats on the next poll and keeps the same package ID.

## Haul ownership

- A job is claimed in the Quasarr database before it is sent: **claimed → attached → removing package → removing files → removed**. The claim holds no links or passwords. Only the winning claimant sends the request.
- Haul has no idempotency key. After an ambiguous response, Quasarr adopts a package only if exactly one matches the job folder, source and instance. No match within two minutes counts as failed, and a package that still shows up later is adopted. Several matches block it.
- Completion is recorded, so clearing finished packages in Haul does not lose a release. An unfinished package that is deleted in Haul fails after a minute.
- Each job has its own folder, `Quasarr/<title>--<random>`, so a release can be grabbed again after a removal that kept its files. Files are deleted through Haul's API, only ever in that folder, and only after the package is gone and no extraction is running.
- Haul's API has no speed. The time left is the remaining size divided by the speed Quasarr sees between its reads.
- The server address, completed folder and import mapping cannot change while Haul still owns jobs. Jobs being removed do not count, so a server that is gone can be replaced: remove its jobs, then save the new address. The token can be replaced at any time. A saved token is never sent to a new address.
- The Linksammler is read before the download list, because packages only move in that direction. A move between both reads shows up twice and is retried. It never looks like a missing package.

## Haul requirements

Quasarr sets up the selected server through its API, as it does with JDownloader: when it is saved, at startup, and when a check fails. It turns on automatic extraction and deleting archives afterwards, and turns off removing archive downloads and asking for archive passwords. Every other setting stays as it is. The only thing a user has to provide is an extractor, which Haul's Docker image includes. A server that still does not fit is refused with the reason.

If the apps see Haul's completed folder under another path, set that path as the import folder mapping.

Which hosters work depends on the plugins and accounts of the Haul server, just as it does with JDownloader.

## Verification

| Area | Evidence |
| --- | --- |
| Update | Startup with an older configuration goes straight to the app, keeps the credentials and records JDownloader. |
| Selection | Both providers work as the first choice, switching keeps running jobs, and rejected settings change nothing. |
| Haul contract | Against a real server: opaque links on two hosters with a dead part, an encrypted multipart archive, several plain files, a wrong password, a dead release, and repeated deletion. |
| Recovery | Lost response, restart, concurrent submission, failed link cleanup, partial deletion, and a switch with pending jobs. |
| JDownloader | Submission fields, dead-link cleanup, package promotion, archive detection and removal match the fixtures. |

Run `uv run ruff check .` and `uv run python -X utf8 -m unittest discover -s tests`.
