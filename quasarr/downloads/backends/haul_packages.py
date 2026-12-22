"""Which Haul packages and output files belong to a job."""

import re
from collections import defaultdict

from quasarr.downloads.backends.haul_http import HaulReadError
from quasarr.downloads.backends.locations import normalize_root

SOURCE = "quasarr"
_MAX_FOLDERS = 32
_ARCHIVE = re.compile(r"\.(?:rar|zip|7z)(?:\.\d+)?$|\.r\d{2}$", re.IGNORECASE)


def positive_int(value):
    return type(value) is int and 0 < value <= 2**63 - 1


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


def within(path, folder):
    """A parent does not count: a manual package may use the completed folder itself."""
    path, folder = path.casefold(), folder.casefold()
    return path == folder or path.startswith(folder + "/")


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
    """Report one exact owner. A foreign package in or below the folder blocks action."""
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
            or within(sanitize_relative(package["targetDir"]), job["target_dir"])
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
            if (
                parent == target
                and metadata is not None
                and (not isinstance(metadata, dict) or metadata.get("id") != native_id)
            ):
                raise HaulReadError()
        return self.folder(parent)

    def verify_output(self, target, package, archive):
        """Return a verdict and the files it is based on.

        True is verified and False is missing or a wrong size. None means the
        listings do not prove either.
        """
        seen = set()
        folder = self.job_folder(target, package["id"])
        if folder is None:
            return False, seen
        if folder[1]:
            return None, seen
        expected = defaultdict(dict)
        for download in package["downloads"]:
            name, subdir = download["name"], download.get("subdir")
            relative = sanitize_relative(subdir) if subdir else ""
            file_path = f"{target}/{relative}" if relative else target
            if "/" in name or "\\" in name or name in expected[file_path]:
                return None, seen
            expected[file_path][name] = download["bytesDone"]
        pending = [target]
        actual = set()
        unknown = False
        visits = 0
        while pending:
            visits += 1
            if archive and visits > _MAX_FOLDERS:
                return None, seen
            path = pending.pop(0)
            entries, extracting = self.folder(path)
            if extracting:
                return None, seen
            for name, entry in entries.items():
                if entry["dir"]:
                    # Plain downloads are only ever in the folders Haul named.
                    if archive or any(
                        within(folder, entry["path"]) for folder in expected
                    ):
                        pending.append(entry["path"])
                    continue
                size = entry.get("size")
                if type(size) is not int or size < 0:
                    unknown = unknown or archive or name in expected.get(path, {})
                    continue
                seen.add((path, name, size))
                if name in expected.get(path, {}):
                    if size == expected[path][name]:
                        actual.add((path, name))
                elif archive and size > 0:
                    # Nothing else writes here. It may be an archive itself.
                    return True, seen
        if not archive and all(
            (path, name) in actual for path, names in expected.items() for name in names
        ):
            return True, seen
        return None if unknown else False, seen
