"""Which Haul packages and output files belong to a job."""

import re
from collections import defaultdict

from quasarr.downloads.backends.haul_http import HaulReadError
from quasarr.downloads.backends.locations import normalize_root

SOURCE = "quasarr"
_STATUSES = {
    "collected",
    "crawling",
    "queued",
    "downloading",
    "paused",
    "extracting",
    "finished",
    "failed",
}
_ARCHIVE = re.compile(r"\.(?:rar|zip|7z)(?:\.\d+)?$|\.r\d{2}$", re.IGNORECASE)


def positive_int(value):
    return type(value) is int and 0 < value <= 2**63 - 1


def archive_name(name):
    return _ARCHIVE.search(name) is not None


def package_views(http):
    """Read the Linksammler first: packages only ever move out of it."""
    collected = _view(http, collector=True)
    packages = _view(http, collector=False)
    started = {package["id"]: package for package in packages}
    # A package that starts between the two reads is in both. The later one counts.
    packages = [
        package
        for package in collected
        if not _same_package(package, started.get(package["id"]))
    ] + packages
    if len({package["id"] for package in packages}) != len(packages):
        raise HaulReadError()
    return packages


def _same_package(package, other):
    return other is not None and all(
        package.get(key) == other.get(key)
        for key in ("targetDir", "source", "externalId")
    )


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
        and package.get("status") in _STATUSES
        and normalize_root(package.get("folder"))
        for package in packages
    ):
        raise HaulReadError()
    return [dict(package, collector=collector) for package in packages]


class PackageIndex:
    """One read of all packages, prepared once to find the owners of many jobs."""

    def __init__(self, packages):
        self._by_id = defaultdict(list)
        self._by_target = defaultdict(list)
        self._by_folder = defaultdict(list)
        for package in packages:
            self._by_id[package["id"]].append(package)
            self._by_target[package["targetDir"]].append(package)
            # Below every parent folder too, so that one lookup finds a whole tree.
            path = normalize_root(package["folder"]).casefold()
            self._by_folder[path].append(package)
            for index, char in enumerate(path):
                if char == "/":
                    self._by_folder[path[:index]].append(package)

    def owned(self, job):
        """Report one exact owner. A foreign package in or below the folder blocks action.

        A parent does not count: a manual package may use the completed folder itself.
        Jobs from before Quasarr sent it have no external ID.
        """
        matches = [
            package
            for package in self._by_target.get(job["target_dir"], ())
            if package["source"] == SOURCE
            and package.get("externalId") in (None, job["package_id"])
            and (job["native_id"] is None or package["id"] == job["native_id"])
        ]
        if len(matches) > 1:
            raise HaulReadError()
        match = matches[0] if matches else None
        folder = normalize_root(f"{job['done_dir']}/{job['target_dir']}").casefold()
        for package in (
            *self._by_id.get(job["native_id"], ()),
            *self._by_folder.get(folder, ()),
        ):
            if package is not match:
                raise HaulReadError()
        return match


def owned_package(job, packages):
    return PackageIndex(packages).owned(job)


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

    def children(self, name):
        """Paths in a folder of the root, or nothing while that folder is missing."""
        if name not in self.folder("")[0]:
            return []
        return [entry["path"] for entry in self.folder(name)[0].values()]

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
