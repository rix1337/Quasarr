"""Conservative URL, archive and filesystem interpretation for Haul."""

import re
from collections import defaultdict
from hashlib import sha256
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from quasarr.downloads.backends.haul_http import HaulReadError, normalize_root

SOURCE = "quasarr"
_MAX_FOLDERS = 32
_ARCHIVE = re.compile(r"\.(?:rar|zip|7z)(?:\.\d+)?$|\.r\d{2}$", re.IGNORECASE)
_VOLUME_PATTERNS = (
    (re.compile(r"(.+)\.part(\d{1,9})\.rar", re.IGNORECASE), 1),
    (re.compile(r"(.+\.(?:rar|zip|7z))\.(\d{1,9})", re.IGNORECASE), 1),
)
_RAR_OLD = re.compile(r"(.+)\.(rar|r\d{2})", re.IGNORECASE)


def positive_int(value):
    return type(value) is int and 0 < value <= 2**63 - 1


def target_dir(package_id, title):
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", title).strip("-_")[:72] or "release"
    return f"Quasarr/{slug}--{sha256(package_id.encode()).hexdigest()}"


def sanitize_segment(value):
    # Haul's engine sanitizes even manually edited targetDir/subdir values.
    cleaned = "".join(
        "_"
        if char in '/\\:*?"<>|' or ord(char) < 32 or 127 <= ord(char) <= 159
        else char
        for char in value
    )
    return cleaned.strip().strip(".").strip()[:240] or "download"


def sanitize_relative(value):
    return "/".join(
        sanitize_segment(part)
        for part in value.replace("\\", "/").split("/")
        if part not in {"", ".", ".."}
    )


def overlapping(left, right):
    left, right = left.casefold(), right.casefold()
    return (
        not left
        or not right
        or left == right
        or left.startswith(right + "/")
        or right.startswith(left + "/")
    )


def map_path(root, relative):
    path_type = (
        PureWindowsPath if re.match(r"^[A-Za-z]:|^\\\\", root) else PurePosixPath
    )
    return str(path_type(root).joinpath(*relative.split("/")))


def valid_urls(raw_urls):
    """Deduplicate in order. Haul silently drops malformed links, so refuse those."""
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
    """Whether Haul finished expanding and checking every link.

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

    Haul requires every link of a package. Parts of different uploads need not
    fit together, so links are never combined across hosters.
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


def archive_name(name):
    return _ARCHIVE.search(name) is not None


def package_views(http):
    """Read the Linksammler first: packages only ever move out of it."""
    packages = _view(http, collector=True) + _view(http, collector=False)
    if len({package["id"] for package in packages}) != len(packages):
        raise HaulReadError()
    return packages


def _view(http, collector):
    packages = (
        http.read("packages", params={"view": "collector"})
        if collector
        else http.read("packages")
    )
    if not isinstance(packages, list) or not all(
        isinstance(package, dict)
        and positive_int(package.get("id"))
        and isinstance(package.get("targetDir"), str)
        and isinstance(package.get("source"), str)
        and isinstance(package.get("downloads"), list)
        and "extract" in package
        and package["extract"] in (None, "pending", "running", "done", "failed")
        for package in packages
    ):
        raise HaulReadError()
    return [dict(package, collector=collector) for package in packages]


def owned_package(job, packages):
    """Report one exact owner. Even overlapping native folders block action."""
    matches = [
        package
        for package in packages
        if package["targetDir"] == job["target_dir"]
        and package["source"] == SOURCE
        and (job["native_id"] is None or package["id"] == job["native_id"])
    ]
    conflicts = [
        package
        for package in packages
        if package not in matches
        and (
            package["id"] == job["native_id"]
            or overlapping(sanitize_relative(package["targetDir"]), job["target_dir"])
        )
    ]
    if conflicts or len(matches) > 1:
        raise HaulReadError()
    return matches[0] if matches else None


class JobFiles:
    """Read only directly listed children of the pinned Haul root."""

    def __init__(self, http, root):
        self.http = http
        self.root = root
        self._listings = {}

    def folder(self, relative):
        if relative in self._listings:
            return self._listings[relative]
        data = self.http.read("files", params={"path": relative})
        if (
            not isinstance(data, dict)
            or data.get("path") != relative
            or normalize_root(data.get("root")) != self.root
            or "extracting" not in data
            or not isinstance(data.get("entries"), list)
        ):
            raise HaulReadError()
        entries = {}
        for entry in data["entries"]:
            if not isinstance(entry, dict):
                raise HaulReadError()
            name = entry.get("name")
            if (
                not isinstance(name, str)
                or not name
                or name in {".", ".."}
                or "/" in name
                or "\\" in name
                or name in entries
                or entry.get("path") != (f"{relative}/{name}" if relative else name)
                or type(entry.get("dir")) is not bool
            ):
                raise HaulReadError()
            entries[name] = entry
        result = (entries, data["extracting"] is not None)
        self._listings[relative] = result
        return result

    def job_folder(self, target, native_id=None):
        """Return None only after a successful ancestor listing proves absence."""
        parent = ""
        for name in target.split("/"):
            entries, extracting = self.folder(parent)
            if extracting:
                raise HaulReadError()
            entry = entries.get(name)
            if entry is None:
                if any(other.casefold() == name.casefold() for other in entries):
                    raise HaulReadError()
                return None
            if (
                not entry["dir"]
                or "extracting" not in entry
                or entry["extracting"] is not None
            ):
                raise HaulReadError()
            parent = entry["path"]
            metadata = entry.get("package")
            if metadata is not None and (
                not isinstance(metadata, dict) or metadata.get("id") != native_id
            ):
                raise HaulReadError()
        return self.folder(parent)

    def verify_output(self, target, package, archive):
        folder = self.job_folder(target, package["id"])
        if folder is None or folder[1]:
            return False
        expected = defaultdict(dict)
        for download in package["downloads"]:
            name, subdir = download["name"], download.get("subdir")
            relative = sanitize_relative(subdir) if subdir else ""
            file_path = f"{target}/{relative}" if relative else target
            if "/" in name or "\\" in name or name in expected[file_path]:
                return False
            expected[file_path][name] = download["bytesDone"]
        pending = [target]
        actual = set()
        extracted = False
        visits = 0
        while pending:
            visits += 1
            if visits > _MAX_FOLDERS:
                return False
            path = pending.pop()
            entries, extracting = self.folder(path)
            if extracting:
                return False
            for name, entry in entries.items():
                if entry["dir"]:
                    pending.append(entry["path"])
                    continue
                size = entry.get("size")
                if type(size) is not int or size < 0:
                    continue
                if name in expected.get(path, {}):
                    if size == expected[path][name]:
                        actual.add((path, name))
                elif (
                    entry.get("kind") != "archive"
                    and not archive_name(name)
                    and size > 0
                ):
                    extracted = True
        return (
            extracted
            if archive
            else all(
                (path, name) in actual
                for path, names in expected.items()
                for name in names
            )
        )
