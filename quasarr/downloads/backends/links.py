"""Which links of a release a downloader gets, and which of its mirrors starts."""

import re
from collections import defaultdict
from urllib.parse import urlsplit

_VOLUME_PATTERNS = (
    (re.compile(r"(.+)\.part(\d{1,9})\.rar", re.IGNORECASE), 1),
    (re.compile(r"(.+\.(?:rar|zip|7z))\.(\d{1,9})", re.IGNORECASE), 1),
)
_RAR_OLD = re.compile(r"(.+)\.(rar|r\d{2})", re.IGNORECASE)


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
    together, so links are never combined across hosters.
    """
    mirrors = defaultdict(list)
    for download in downloads:
        host = (urlsplit(download["url"]).hostname or "").removeprefix("www.")
        mirrors[download.get("pluginId") or host].append(download)

    candidates = []
    for links in mirrors.values():
        chosen, names = [], set()
        for link in links:
            if link.get("online") != "online":
                continue
            # A second upload of the same file on this hoster is redundant.
            key = (link.get("subdir") or "", link["name"].casefold())
            if key not in names:
                names.add(key)
                chosen.append(link)
        rest = [
            link
            for link in links
            if link.get("online") != "online"
            and (link.get("subdir") or "", link["name"].casefold()) not in names
        ]
        if any(link.get("online") == "offline" for link in rest):
            continue
        if not _volumes_complete(names):
            continue
        candidates.append((not rest, names, chosen + rest))

    # Verified mirrors go first, unless another one shows that files are missing.
    verified = [c for c in candidates if c[0]]
    for _, names, links in verified or candidates:
        if not any(names < other for _, other, _ in verified):
            return {link["id"] for link in links}
    return set()


def _volumes_complete(names):
    sets = defaultdict(set)
    for subdir, name in names:
        for index, (pattern, first) in enumerate(_VOLUME_PATTERNS):
            if match := pattern.fullmatch(name):
                sets[subdir, index, match[1], first].add(int(match[2]))
                break
        else:
            if match := _RAR_OLD.fullmatch(name):
                number = 0 if match[2] == "rar" else int(match[2][1:]) + 1
                sets[subdir, "old", match[1], 0].add(number)
    return all(
        numbers == set(range(first, first + len(numbers)))
        for (*_, first), numbers in sets.items()
    )
