"""Remove completed downloads whose import history confirms the queue warning."""

import time

from quasarr.downloads.packages import delete_package, get_packages
from quasarr.i18n import translate
from quasarr.providers import radarr_api, sonarr_api
from quasarr.providers.log import info, quiet_logging

_NO_ELIGIBLE_FILES = "No files found are eligible for import in "
# The emulated SABnzbd client reports usenet, the native API client directDownload.
_PROTOCOLS = ("usenet", "directDownload")


def _records(client, path, **params):
    records = []
    page = 1
    while True:
        result = client._get(path, params={**params, "page": page, "pageSize": 100})
        if not isinstance(result, dict):
            return []
        rows = result.get("records")
        total = result.get("totalRecords")
        if (
            not isinstance(rows, list)
            or not all(isinstance(row, dict) for row in rows)
            or type(total) is not int
            or result.get("page") != page
        ):
            return []
        records.extend(rows)
        if len(records) >= total:
            return records if len(records) == total else []
        if not rows:
            return []
        page += 1


def _no_eligible_files(row):
    messages = row.get("statusMessages")
    if (
        not isinstance(messages, list)
        or len(messages) != 1
        or not isinstance(messages[0], dict)
    ):
        return False
    details = messages[0].get("messages")
    return (
        row.get("protocol") in _PROTOCOLS
        and row.get("status") == "completed"
        and row.get("trackedDownloadStatus") == "warning"
        and row.get("trackedDownloadState") == "importPending"
        and isinstance(details, list)
        and len(details) == 1
        and isinstance(details[0], str)
        and details[0].startswith(_NO_ELIGIBLE_FILES)
    )


def _confirmed_import(client, download_id, rows, item_key):
    expected = {row.get(item_key) for row in rows}
    records = _records(
        client,
        "/history",
        downloadId=download_id,
        sortKey="date",
        sortDirection="descending",
    )
    latest = {}
    grabbed = set()
    for record in records:
        if str(record.get("downloadId", "")).casefold() != download_id.casefold():
            return False
        item = record.get(item_key)
        if type(item) is not int or item <= 0:
            return False
        event = record.get("eventType")
        latest.setdefault(item, event)
        if event == "grabbed":
            grabbed.add(item)
    return (
        bool(grabbed)
        and expected <= grabbed
        and all(event == "downloadFolderImported" for event in latest.values())
    )


@quiet_logging()
def _remove_imported_downloads(shared_state):
    confirmed = set()
    for api, item_key in ((sonarr_api, "episodeId"), (radarr_api, "movieId")):
        client = api.get_client(shared_state)
        if client is None:
            continue
        by_download = {}
        for row in _records(client, "/queue"):
            download_id = row.get("downloadId")
            if isinstance(download_id, str) and download_id.casefold().startswith(
                "quasarr_"
            ):
                by_download.setdefault(download_id.casefold(), []).append(row)
        for download_id, rows in by_download.items():
            if all(map(_no_eligible_files, rows)) and _confirmed_import(
                client, rows[0]["downloadId"], rows, item_key
            ):
                confirmed.add(download_id)

    if not confirmed:
        return []
    packages = get_packages(shared_state, auto_start=False)
    if packages.get("unavailable_backends"):
        return []
    confirmed.difference_update(
        str(row.get("nzo_id", "")).casefold() for row in packages["queue"]
    )
    removed = []
    for row in packages["history"]:
        package_id = row.get("nzo_id")
        if (
            row["status"] == "Completed"
            and isinstance(package_id, str)
            and package_id.casefold() in confirmed
            and delete_package(shared_state, package_id, delete_files=True)
        ):
            confirmed.remove(package_id.casefold())
            removed.append(package_id)
    return removed


def clean_imported_downloads(shared_state):
    for package_id in _remove_imported_downloads(shared_state):
        info(
            translate(
                "Cleaned up imported download {package_id}", package_id=package_id
            )
        )


def run_import_cleanup(shared_state):
    while True:
        try:
            clean_imported_downloads(shared_state)
        except Exception:
            # This background check retries on the next pass.
            pass
        time.sleep(60)
