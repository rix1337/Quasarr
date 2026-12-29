# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import threading

from quasarr.constants import ARCHIVE_EXTENSIONS
from quasarr.i18n import translate
from quasarr.providers.log import trace
from quasarr.providers.myjd_api import (
    MYJDException,
    RequestTimeoutException,
    TokenExpiredException,
)

_JD_ERRORS = (TokenExpiredException, RequestTimeoutException, MYJDException)

# The JDownloader lists last read successfully. With last_known=True (the
# native API), a disconnected JDownloader or a failed query is answered from
# these, so Sonarr and Radarr see their downloads unchanged instead of a
# failed or empty queue (both count a failed queue request against the
# download client). The legacy API keeps its original behavior.
_last_known_lock = threading.Lock()
_last_known = {}


def _recall(name):
    with _last_known_lock:
        return list(_last_known.get(name) or [])


class JDPackageCache:
    """
    Caches JDownloader package/link queries within a single request.

    IMPORTANT: This cache is ONLY valid for the duration of ONE get_packages()
    or delete_package() call. JDownloader state can be modified at any time by
    the user or third-party tools, so cached data must NEVER persist across
    separate requests.

    This reduces redundant API calls within a single operation where the same
    data (e.g., linkgrabber_links) is needed multiple times.

    The one exception is the last known state, used only with
    ``last_known=True``: when JDownloader cannot be read, a list falls back to
    what was last read successfully and the cache is marked ``stale``. Callers
    must not remove or start anything based on stale data; it only keeps
    queues from looking empty during an outage.
    """

    def _checked(self, value):
        """JDownloader's transport returns False when the request failed."""
        if not isinstance(value, list):
            # The legacy API reports this as an error, never as an empty queue
            raise (MYJDException if self._last_known or self._strict else TypeError)(
                "JDownloader returned no data"
            )
        if any(not isinstance(row, dict) for row in value):
            raise MYJDException("Invalid package or link response")
        return value

    def remember(self):
        """Keep this read as the last known state, if JDownloader answered
        every list. Lists from different reads are never mixed: a package
        moving from the linkgrabber to the downloader in between would be
        missing from both."""
        if self.stale or not self._fresh:
            return
        with _last_known_lock:
            _last_known.update(self._fresh)

    def _fallback(self, name, e):
        """Value for a failed JDownloader query."""
        if not self._last_known:
            if self._strict or not isinstance(e, _JD_ERRORS):
                raise e
            self.read_failed = True
            return []
        self.stale = True
        # A partial read is never used, so do not wait for further timeouts.
        self._device = None
        return _recall(name)

    @property
    def device(self):
        return self._device

    def __init__(self, device, last_known=False, strict=False):
        """strict: raise every failed read as a JDownloader error, for callers
        that reconnect and retry."""
        trace(translate("Initializing new cache instance"))
        self._device = device
        self._last_known = last_known
        self._strict = strict
        self._fresh = {}
        # True when any list came from the last known state instead of
        # JDownloader. Changes to JDownloader must then be skipped.
        self.stale = last_known and device is None
        # Without the last known state: a list could not be read
        self.read_failed = False
        self.collection_check_failed = False
        self._linkgrabber_packages = None
        self._linkgrabber_links = None
        self._downloader_packages = None
        self._downloader_links = None
        self._archive_cache = {}  # package_uuid -> bool (is_archive)
        self._is_collecting = None
        # Stats tracking
        self._api_calls = 0
        self._cache_hits = 0

    def get_stats(self):
        """Return cache statistics string."""
        pkg_count = len(self._downloader_packages or []) + len(
            self._linkgrabber_packages or []
        )
        link_count = len(self._downloader_links or []) + len(
            self._linkgrabber_links or []
        )
        return f"{self._api_calls} API calls | {pkg_count} packages, {link_count} links cached"

    @property
    def linkgrabber_packages(self):
        if self._linkgrabber_packages is None:
            trace(translate("Fetching linkgrabber_packages from API"))
            self._api_calls += 1
            try:
                self._linkgrabber_packages = self._checked(
                    self._device.linkgrabber.query_packages()
                )
                self._fresh["linkgrabber_packages"] = self._linkgrabber_packages
                trace(
                    translate(
                        "Retrieved {count} linkgrabber packages",
                        count=len(self._linkgrabber_packages),
                    )
                )
            except Exception as e:
                trace(translate("Failed to fetch linkgrabber_packages: {e}", e=e))
                self._linkgrabber_packages = self._fallback("linkgrabber_packages", e)
        else:
            self._cache_hits += 1
            trace(
                translate(
                    "Using cached linkgrabber_packages ({count} packages)",
                    count=len(self._linkgrabber_packages),
                )
            )
        return self._linkgrabber_packages

    @property
    def linkgrabber_links(self):
        if self._linkgrabber_links is None:
            trace(translate("Fetching linkgrabber_links from API"))
            self._api_calls += 1
            try:
                self._linkgrabber_links = self._checked(
                    self._device.linkgrabber.query_links()
                )
                self._fresh["linkgrabber_links"] = self._linkgrabber_links
                trace(
                    translate(
                        "Retrieved {count} linkgrabber links",
                        count=len(self._linkgrabber_links),
                    )
                )
            except Exception as e:
                trace(translate("Failed to fetch linkgrabber_links: {e}", e=e))
                self._linkgrabber_links = self._fallback("linkgrabber_links", e)
        else:
            self._cache_hits += 1
            trace(
                translate(
                    "Using cached linkgrabber_links ({count} links)",
                    count=len(self._linkgrabber_links),
                )
            )
        return self._linkgrabber_links

    @property
    def downloader_packages(self):
        if self._downloader_packages is None:
            trace(translate("Fetching downloader_packages from API"))
            self._api_calls += 1
            try:
                self._downloader_packages = self._checked(
                    self._device.downloads.query_packages()
                )
                self._fresh["downloader_packages"] = self._downloader_packages
                trace(
                    translate(
                        "Retrieved {count} downloader packages",
                        count=len(self._downloader_packages),
                    )
                )
            except Exception as e:
                trace(translate("Failed to fetch downloader_packages: {e}", e=e))
                self._downloader_packages = self._fallback("downloader_packages", e)
        else:
            self._cache_hits += 1
            trace(
                translate(
                    "Using cached downloader_packages ({count} packages)",
                    count=len(self._downloader_packages),
                )
            )
        return self._downloader_packages

    @property
    def downloader_links(self):
        if self._downloader_links is None:
            trace(translate("Fetching downloader_links from API"))
            self._api_calls += 1
            try:
                self._downloader_links = self._checked(
                    self._device.downloads.query_links()
                )
                self._fresh["downloader_links"] = self._downloader_links
                trace(
                    translate(
                        "Retrieved {count} downloader links",
                        count=len(self._downloader_links),
                    )
                )
            except Exception as e:
                trace(translate("Failed to fetch downloader_links: {e}", e=e))
                self._downloader_links = self._fallback("downloader_links", e)
        else:
            self._cache_hits += 1
            trace(
                translate(
                    "Using cached downloader_links ({count} links)",
                    count=len(self._downloader_links),
                )
            )
        return self._downloader_links

    @property
    def is_collecting(self):
        if self._is_collecting is None:
            trace(translate("Checking is_collecting from API"))
            self._api_calls += 1
            try:
                self._is_collecting = self._device.linkgrabber.is_collecting()
                if not isinstance(self._is_collecting, bool):
                    self.collection_check_failed = True
                    self._is_collecting = False
                trace(f"is_collecting = {self._is_collecting}")
            except Exception as e:
                trace(translate("Failed to check is_collecting: {e}", e=e))
                self.collection_check_failed = True
                if self._last_known:
                    self.stale = True
                elif not isinstance(e, _JD_ERRORS):
                    raise
                self._is_collecting = False
        else:
            self._cache_hits += 1
            trace(
                translate(
                    "Using cached is_collecting = {_is_collecting}",
                    _is_collecting=self._is_collecting,
                )
            )
        return self._is_collecting

    def _has_archive_extension(self, package_uuid, links):
        """Check if any link in the package has an archive file extension."""
        for link in links:
            if link.get("packageUUID") != package_uuid:
                continue
            name = link.get("name", "")
            name_lower = name.lower()
            for ext in ARCHIVE_EXTENSIONS:
                if name_lower.endswith(ext):
                    trace(
                        translate(
                            "Found archive extension '{ext}' in file '{name}' for package {package_uuid}",
                            ext=ext,
                            name=name,
                            package_uuid=package_uuid,
                        )
                    )
                    return True
        return False

    def _bulk_detect_archives(self, package_uuids):
        """
        Detect archives for multiple packages in ONE API call.

        Returns:
            tuple: (confirmed_archives: set, api_succeeded: bool)
            - confirmed_archives: Package UUIDs confirmed as archives
            - api_succeeded: Whether the API call worked (for fallback decisions)
        """
        confirmed_archives = set()

        if not package_uuids:
            trace(translate("_bulk_detect_archives called with empty package_uuids"))
            return confirmed_archives, True

        package_list = list(package_uuids)
        trace(
            translate(
                "Bulk archive detection for {count} packages", count=len(package_list)
            )
        )

        try:
            self._api_calls += 1
            archive_infos = self._device.extraction.get_archive_info([], package_list)
            trace(
                translate(
                    "get_archive_info returned {count} results",
                    count=len(archive_infos) if archive_infos else 0,
                )
            )

            if archive_infos:
                for i, archive_info in enumerate(archive_infos):
                    if archive_info:
                        trace(f"archive_info[{i}] = {archive_info}")
                        # Try to get packageUUID from response
                        pkg_uuid = archive_info.get("packageUUID")
                        if pkg_uuid:
                            trace(
                                translate(
                                    "Confirmed archive via packageUUID: {pkg_uuid}",
                                    pkg_uuid=pkg_uuid,
                                )
                            )
                            confirmed_archives.add(pkg_uuid)
                        else:
                            # Log what fields ARE available for debugging
                            trace(
                                translate(
                                    "archive_info has no packageUUID, available keys: {list}",
                                    list=list(archive_info.keys()),
                                )
                            )
                    else:
                        trace(translate("archive_info[{i}] is empty/None", i=i))

            trace(
                translate(
                    "Bulk detection confirmed {count} archives: {confirmed_archives}",
                    count=len(confirmed_archives),
                    confirmed_archives=confirmed_archives,
                )
            )
            return confirmed_archives, True

        except Exception as e:
            trace(
                translate(
                    "Bulk archive detection API FAILED: {type_name}: {e}",
                    type_name=type(e).__name__,
                    e=e,
                )
            )
            return confirmed_archives, False

    def detect_all_archives(self, packages, links, *, grouped_links=None):
        """
        Detect archives for all packages efficiently.

        Uses ONE bulk API call, then applies safety fallbacks for packages
        where detection was uncertain.

        Args:
            packages: List of downloader packages
            links: List of downloader links (for extension fallback)
            grouped_links: Optional package index for this same snapshot

        Returns:
            Set of package UUIDs that should be treated as archives
        """
        if not packages:
            trace(translate("detect_all_archives called with no packages"))
            return set()

        all_package_uuids = {p.get("uuid") for p in packages if p.get("uuid")}
        trace(
            translate(
                "detect_all_archives for {count} packages", count=len(all_package_uuids)
            )
        )

        # ONE bulk API call for all packages
        confirmed_archives, api_succeeded = self._bulk_detect_archives(
            all_package_uuids
        )
        trace(
            translate(
                "Bulk API succeeded={api_succeeded}, confirmed={count} archives",
                api_succeeded=api_succeeded,
                count=len(confirmed_archives),
            )
        )

        # For packages NOT confirmed as archives, apply safety fallbacks
        unconfirmed = all_package_uuids - confirmed_archives
        trace(
            translate("{count} packages need fallback checking", count=len(unconfirmed))
        )

        for pkg_uuid in unconfirmed:
            # Fallback 1: Check file extensions
            candidates = (
                grouped_links.get(pkg_uuid, ()) if grouped_links is not None else links
            )
            if self._has_archive_extension(pkg_uuid, candidates):
                trace(
                    translate(
                        "Package {pkg_uuid} confirmed as archive via extension fallback",
                        pkg_uuid=pkg_uuid,
                    )
                )
                confirmed_archives.add(pkg_uuid)
            # Fallback 2: If bulk API failed completely, assume archive (safe)
            elif not api_succeeded:
                trace(
                    translate(
                        "SAFETY - Bulk API failed, assuming package {pkg_uuid} is archive",
                        pkg_uuid=pkg_uuid,
                    )
                )
                confirmed_archives.add(pkg_uuid)
            else:
                trace(
                    translate(
                        "Package {pkg_uuid} confirmed as NON-archive (API worked, no extension match)",
                        pkg_uuid=pkg_uuid,
                    )
                )

        # Cache results for is_package_archive() lookups
        for pkg_uuid in all_package_uuids:
            self._archive_cache[pkg_uuid] = pkg_uuid in confirmed_archives

        trace(
            translate(
                "Final archive detection: {count}/{count_2} packages are archives",
                count=len(confirmed_archives),
                count_2=len(all_package_uuids),
            )
        )
        return confirmed_archives

    def is_package_archive(self, package_uuid, links=None):
        """
        Check if a package contains archive files.

        Prefer calling detect_all_archives() first for efficiency.
        This method is for single lookups or cache hits.

        SAFETY: On API error, defaults to True (assume archive) to prevent
        premature "finished" status.
        """
        if package_uuid is None:
            trace(translate("is_package_archive called with None UUID"))
            return False

        if package_uuid in self._archive_cache:
            self._cache_hits += 1
            cached = self._archive_cache[package_uuid]
            trace(
                translate(
                    "is_package_archive({package_uuid}) = {cached} (cached)",
                    package_uuid=package_uuid,
                    cached=cached,
                )
            )
            return cached

        trace(
            translate(
                "is_package_archive({package_uuid}) - cache miss, querying API",
                package_uuid=package_uuid,
            )
        )

        # Single package lookup (fallback if detect_all_archives wasn't called)
        is_archive = None
        api_failed = False

        try:
            self._api_calls += 1
            archive_info = self._device.extraction.get_archive_info([], [package_uuid])
            trace(
                translate(
                    "Single get_archive_info returned: {archive_info}",
                    archive_info=archive_info,
                )
            )
            # Original logic: is_archive = True if archive_info and archive_info[0] else False
            is_archive = True if archive_info and archive_info[0] else False
            trace(
                translate("API says is_archive = {is_archive}", is_archive=is_archive)
            )
        except Exception as e:
            api_failed = True
            trace(
                translate(
                    "Single archive detection API FAILED for {package_uuid}: {type_name}: {e}",
                    package_uuid=package_uuid,
                    type_name=type(e).__name__,
                    e=e,
                )
            )

        # Fallback: check file extensions if API failed or returned False
        if (api_failed or not is_archive) and links:
            if self._has_archive_extension(package_uuid, links):
                trace(
                    translate(
                        "Package {package_uuid} confirmed as archive via extension fallback",
                        package_uuid=package_uuid,
                    )
                )
                is_archive = True

        # SAFETY: If API failed and no extension detected, assume archive (conservative)
        if is_archive is None:
            trace(
                translate(
                    "SAFETY - Detection uncertain for {package_uuid}, assuming archive",
                    package_uuid=package_uuid,
                )
            )
            is_archive = True

        self._archive_cache[package_uuid] = is_archive
        trace(
            translate(
                "is_package_archive({package_uuid}) = {is_archive} (final)",
                package_uuid=package_uuid,
                is_archive=is_archive,
            )
        )
        return is_archive
