# Downloader backends for Quasarr

Quasarr sends downloads to JDownloader, Haul or pyLoad-ng. All three are full providers: the user picks one in the setup wizard or under **Settings → Downloader** and can switch at any time. There is no feature flag, no preferred provider and no automatic rerouting between them.

Quasarr only talks to a downloader through its API, also to have files deleted. It never mounts or opens the downloader's folders.

Quasarr finds releases, handles protected links, applies the mirror policy and presents queue and history through its SABnzbd-compatible API. A backend accepts links, reports progress and extraction, and removes jobs. What happens to the files then is up to the downloader.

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
| `POST /api/downloader/settings` | Needs the Quasarr API key. Takes `backend` and, for Haul and pyLoad, `url` and `token`. `activate: false` updates the saved connection without switching. A rejected candidate leaves the old selection intact. |
| `GET /api/downloader/status` | Needs the Quasarr API key. Returns `selected` and a `backends` object with configured, reachable, ready and reason. Never credentials. |
| SABnzbd and package routes | Same IDs, categories, order and slot shapes for every provider. |

## Backend contract

The [protocol](quasarr/downloads/backends/contract.py) and [resolver](quasarr/downloads/backends/__init__.py) keep provider payloads private. All backends use the [shared slot formatters](quasarr/downloads/packages/presentation.py).

| Operation | Contract |
| --- | --- |
| `submit(request)` | Accepts one release: package ID, title, ordered URLs, download password, archive password. Returns `accepted`, `rejected`, `unavailable` or `unknown` with a safe reason. An `unknown` outcome counts as owned and is never sent again. |
| `snapshot(advance=True)` | Reports progress and outcomes. `advance=True` also starts staged packages. `advance=False` never changes anything. An unavailable provider is reported as such, not as an empty queue. `records` carries the same jobs for the DDL API at `/api/v1`, or their last known state. With JDownloader alone, the SABnzbd-compatible API waits for JDownloader. |
| `remove(package_id, delete_files=True)` | Removes exactly the identified job. `delete_files` has the downloader delete the files of that job through its API. pyLoad needs a script for that, see below. Reports success only once removal is confirmed and can be repeated. Haul and pyLoad remember a removal they cannot do yet, and polling finishes it. |
| `health()` | Returns configured, reachable and ready with a redacted reason. |

Every provider gets the same request. A release that has separate passwords for its links and its archives passes both on. Haul and pyLoad share the [job store](quasarr/downloads/backends/job_store.py) that records ownership.

## How a download runs

| Step | JDownloader | Haul | pyLoad |
| --- | --- | --- | --- |
| Stage | Linkgrabber | Linksammler (`POST /api/links` with `start: false`) | Collector (`addPackage` without links, then `setPackageData` and `addFiles`) |
| Check links | JDownloader's availability check | Haul's folder expansion and link check | Results of the few plugins that have a check, for up to 20 seconds |
| Pick a mirror | Dead mirrors are removed when another one is complete | One complete hoster is kept, the other links are deleted | One hoster starts, the others wait in the collector and follow if it fails |
| Start | Move to the download list | `POST /api/packages/{id}/start` | `pushToQueue` |
| Finish | Extraction reported by JDownloader | Haul reports the package as `finished` | Every link is finished and, with archives, pyLoad has extracted nothing for 30 seconds |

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
- Every package carries Quasarr's package ID as `externalId` and the download category as `category`, so Haul can show automated downloads apart from others. Older Haul versions ignore both.
- Haul has no idempotency key, and an `externalId` may occur more than once. After an ambiguous response, Quasarr adopts a package only if exactly one matches the job folder, source and instance, and has no other `externalId`. No match within two minutes counts as failed, and a package that still shows up later is adopted. Several matches block it.
- Completion is recorded, so clearing finished packages in Haul does not lose a release. An unfinished package that is deleted in Haul fails after a minute.
- Each job has its own folder, `Quasarr/<title>`. It gets a number, as in `Quasarr/<title>-2`, if another job or package uses the folder or files are still in it, for example after a removal that kept them. The folder of a removed job that Haul never confirmed also stays reserved, because its package may still arrive. Haul is asked before the job is claimed. Without an answer nothing is submitted. Files are deleted through Haul's API, only ever in that folder, and only after the package is gone and no extraction is running.
- State and time left are the ones Haul reports for the package. Quasarr does not work them out from the single files.
- The server address, completed folder and import mapping cannot change while Haul still owns jobs. Jobs being removed do not count, so a server that is gone can be replaced: remove its jobs, then save the new address. The token can be replaced at any time. A saved token is never sent to a new address.
- The Linksammler is read before the download list, because packages only move in that direction. A move between both reads shows up twice and is retried. It never looks like a missing package.

## Haul requirements

Haul 0.1.24 or newer. An older version is refused with a request to update.

Quasarr never changes Haul's settings. Each package brings its own options: extract, delete the archives afterwards, keep the downloads in the list, and do not ask for archive passwords. The only thing a user has to provide is an extractor, which Haul's Docker image includes. A server that does not fit is refused with the reason.

The apps must see Haul's completed folder under the same path as Haul.

Which hosters work depends on the plugins and accounts of the Haul server, just as it does with JDownloader.

## pyLoad ownership

- Jobs go through the same states as with Haul. pyLoad has no idempotency key and no source field, so Quasarr creates an empty package, stores its ID, and tags its password with `[quasarr-<claim>]` before adding links. Links that may have arrived are never sent again.
- The tag stays on packages in the collector and is removed from the one that starts, because pyLoad uses the package password for extraction.
- Each job has its own folder, `Quasarr-<title>--<random>`, directly in pyLoad's download folder. Quasarr only names that folder and never opens it. A mirror that follows a failed one gets a new folder.
- Another package in the same folder blocks every action on the job.
- Completion is recorded, so clearing finished packages in pyLoad does not lose a release. An unfinished package that is deleted in pyLoad fails after a minute.
- The server address and its download folder cannot change while pyLoad still owns jobs. The API key can.

- pyLoad's API cannot delete files. When files should go, Quasarr puts `[quasarr-delete]` into the package password and then deletes the package. pyLoad runs its `package_deleted` scripts with the folder and the password, and the script from the help page deletes the folder. Without the script the files stay, and Quasarr cannot tell.
- An empty package is found again by its name if the answer to `addPackage` is lost.

## pyLoad requirements

pyLoad-ng 0.5 (Python 3) with API key support. pyLoad 0.4 is refused with a clear message. The API key belongs to an administrator or a user with List, Add, Modify, Delete and Settings.

Quasarr sets up the selected server through its API, as it does with JDownloader: when it is saved, at startup, and when a check fails. Every other setting stays as it is:

- Each package gets its own folder.
- `ExtractArchive` is activated, does not wait for all downloads, unpacks next to the archive, and deletes archives afterwards instead of moving them to the trash.

A server that still does not fit is refused with the reason.

The apps must see pyLoad's download folder under the same path as pyLoad.

### What pyLoad lacks

| Missing in pyLoad | Decision |
| --- | --- |
| File API, and deleting files with a package | An optional script in pyLoad does it when Quasarr asks for it, see above. |
| Extraction result | A release with archives is complete once pyLoad has extracted nothing for 30 seconds, measured between real reads. A failed extraction looks the same, and the app then finds nothing to import. |
| Link check before the download (most plugins) | Links start unchecked. The other mirrors stay in the collector and the next one starts when a link is offline or fails. |
| Opening folder links in the collector | Folder links are skipped. Once queued, pyLoad opens them into new packages that start at once in folders Quasarr does not know. If a busy pyLoad opens one in the collector, the result is merged. |
| Mirrors | Quasarr picks complete hosters itself, as with Haul. Links that no plugin knows go last. |
| Separate link and archive passwords | The archive password wins, because a wrong one fails every time. |
| Idempotency key and source field | Claim, tag and own folder, see above. |
| More than 100 requests per minute | Polls share one read for 10 seconds, the health check runs every minute, and a grab waits when pyLoad refuses a request. Polls and removals never wait. The next poll repeats what was refused. |
| Stopping an extraction | A removal waits until it is done, and polling finishes it. |
| Time left of a package | The remaining size divided by the speed of its running links. While a size or the speed is unknown, the SABnzbd API reports `23:59:59`, because Radarr and Sonarr drop the whole queue over an empty value. |

## Verification

| Area | Evidence |
| --- | --- |
| Update | Startup with an older configuration goes straight to the app, keeps the credentials and records JDownloader. |
| Selection | Every provider works as the first choice, switching keeps running jobs, and rejected settings change nothing. |
| Haul contract | Against a real server: opaque links on two hosters with a dead part, an encrypted multipart archive, several plain files, a wrong password, a dead release, and repeated deletion. |
| pyLoad contract | Against a real pyLoad-ng 0.5 server: an offline mirror replaced by a complete one, an encrypted multipart archive, nested archives, a plain file, a dead release, the request limit, and removal. |
| Recovery | Lost response, restart, concurrent submission, failed link cleanup, partial deletion, and a switch with pending jobs. |
| JDownloader | Submission fields, dead-link cleanup, package promotion, archive detection and removal match the fixtures. |

Run `uv run ruff check .` and `uv run python -X utf8 -m unittest discover -s tests`.
