"""Which links of a release a downloader gets, and which of its mirrors starts."""

import math
import re
from collections import defaultdict
from urllib.parse import urlsplit

_VOLUME_PATTERNS = (
    (re.compile(r"(.+)\.part(\d{1,9})\.rar", re.IGNORECASE), 1),
    (re.compile(r"(.+\.(?:rar|zip|7z))\.(\d{1,9})", re.IGNORECASE), 1),
)
_RAR_OLD = re.compile(r"(.+)\.(rar|r\d{2})", re.IGNORECASE)
_FILE_NAME = re.compile(r".+\.(?!html?$|php$)(?:[a-z][a-z0-9]{1,3}|7z)", re.IGNORECASE)


def valid_urls(raw_urls):
    """Deduplicate in order. A downloader may silently drop malformed links, so refuse those."""
    urls = list(dict.fromkeys(raw_urls))
    for url in urls:
        try:
            part = urlsplit(url)
            port = part.port
        except ValueError:
            return []
        if (
            not url.startswith(("http://", "https://"))
            or not part.hostname
            or port == 0
            or any(
                char.isspace() or ord(char) < 32 or 127 <= ord(char) <= 159
                for char in url
            )
            or any(char in url for char in "<>\"'")
            or url.endswith((",", ";"))
        ):
            return []
    return urls


def links_resolved(downloads, timed_out):
    """Whether the downloader finished expanding and checking every link.

    Hosters without a link check never report a result, so waiting for one is
    bounded. Folder expansion always ends and has no such limit.
    """
    return bool(downloads) and all(
        download["status"] != "crawling"
        and (
            timed_out
            or download.get("online") in ("online", "offline")
            or download.get("error")
        )
        for download in downloads
    )


def choose_mirror(downloads):
    """Pick the links of one hoster that covers the release, in submission order.

    Every link of a package is needed. Parts of different uploads need not fit
    together, so links are never combined across hosters. Haul lists the same file
    on other hosters only as "mirrors" of one download, which counts for each of them.
    """
    mirrors = defaultdict(list)
    for download in downloads:
        for link in (download, *(download.get("mirrors") or ())):
            host = (urlsplit(link["url"]).hostname or "").removeprefix("www.")
            mirrors[link.get("pluginId") or host].append(
                {**download, "online": link.get("online")}
            )

    candidates, incomplete = [], []
    for links in mirrors.values():
        chosen, names = [], set()
        for link in links:
            if link.get("online") != "online":
                continue
            # A second upload of the same file on this hoster is redundant.
            key = _file_key(link)
            if key not in names:
                names.add(key)
                chosen.append(link)
        rest = [
            link
            for link in links
            if link.get("online") != "online" and _file_key(link) not in names
        ]
        if any(link.get("online") == "offline" for link in rest):
            # Still tells which files the release has, so a shorter mirror cannot pass.
            incomplete.append(
                names | {key for key in map(_file_key, rest) if _names_a_file(key[1])}
            )
            continue
        unchecked = {_file_key(link) for link in rest}
        opaque = {key for key in unchecked if not _names_a_file(key[1])}
        names |= unchecked
        # A link that does not tell its file may be a volume that seems missing.
        if _missing_volumes(names - opaque) > len(opaque):
            continue
        candidates.append((not rest, names, names - opaque, chosen + rest))

    # Verified mirrors go first, and only another verified one can rule them out.
    pool = [c for c in candidates if c[0]] or candidates
    listings = [known for _, _, known, _ in pool] + incomplete
    for _, names, _, links in pool:
        # Another mirror with these files and more shows that some are missing.
        if not any(names < known for known in listings):
            return {link["id"] for link in links}
    return set()


def _file_key(link):
    return link.get("subdir") or "", link["name"].casefold()


def _names_a_file(name):
    """Whether an unchecked link tells its file, rather than just an ID or a URL."""
    return "/" not in name and (
        _volume(name) is not None or _FILE_NAME.fullmatch(name) is not None
    )


def _volume(name):
    """The volume set a file belongs to, its first number and the file's own."""
    for index, (pattern, first) in enumerate(_VOLUME_PATTERNS):
        if match := pattern.fullmatch(name):
            return (index, match[1]), first, int(match[2])
    if match := _RAR_OLD.fullmatch(name):
        return ("old", match[1]), 0, 0 if match[2] == "rar" else int(match[2][1:]) + 1
    return None


def _missing_volumes(names):
    """How many volumes the numbering of the others shows to be missing."""
    sets = defaultdict(set)
    for subdir, name in names:
        if volume := _volume(name):
            volume_set, first, number = volume
            sets[subdir, volume_set, first].add(number)
    return sum(
        # A number below the first one fits no set, so no other file completes it.
        math.inf if min(numbers) < first else max(numbers) - first + 1 - len(numbers)
        for (*_, first), numbers in sets.items()
    )
