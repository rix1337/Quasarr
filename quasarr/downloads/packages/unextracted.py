# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""Archives that JDownloader finished downloading but never starts to extract.

Kept in the shared state like `jd_submissions`, so every worker sees the same
timers and a restart only starts the wait again.
"""

import time

from quasarr.downloads.packages.jd_status import (
    get_links_comment,
    is_extraction_complete,
    is_quasarr_package,
)
from quasarr.storage.lock import get_lock, with_lock

_KEY = "unextracted_archives"
WAIT_SECONDS = 30 * 60
# Nobody looked for this long, so an extraction may have run in between.
MAX_OBSERVATION_GAP = 15 * 60
UNEXTRACTED_ERROR = "Archive downloaded but not extracted for 30 minutes"


def _extraction(link):
    return str(link.get("extractionStatus") or "").lower()


def _waits_for_extraction(package, links):
    if not is_quasarr_package(package.get("comment")) and not is_quasarr_package(
        get_links_comment(package, links)
    ):
        return False
    try:
        complete = 0 < int(package["bytesTotal"]) <= int(package["bytesLoaded"])
    except (KeyError, TypeError, ValueError):
        complete = False
    # JDownloader leaves unneeded recovery volumes without any download state.
    downloaded = [
        link for link in links if not (complete and link.get("finished") is None)
    ]
    return (
        bool(downloaded)
        and all(link.get("finished") is True for link in downloaded)
        and not any(
            _extraction(link) == "successful"
            or is_extraction_complete(link.get("status"))
            for link in links
        )
    )


@with_lock(get_lock(_KEY))
def find_unextracted_archives(shared_state, archives, all_links):
    """Return the UUIDs of archives that waited too long for an extraction.

    `archives` holds one (package, links) pair for every archive package. The
    parts of such a package do not form one archive, for example because mirrors
    name them differently. JDownloader extracts one archive after another, so
    the wait only counts while it extracts nothing at all.
    """
    now = time.monotonic()
    previous = shared_state.values.get(_KEY) or {}
    current = {}
    if not any(_extraction(link) == "running" for link in all_links):
        for package, links in archives:
            if _waits_for_extraction(package, links):
                since, seen = previous.get(package.get("uuid"), (now, now))
                if now - seen > MAX_OBSERVATION_GAP:
                    since = now
                current[package.get("uuid")] = (since, now)
    if current != previous:
        shared_state.values[_KEY] = current
    return {uuid for uuid, (since, _) in current.items() if now - since >= WAIT_SECONDS}
