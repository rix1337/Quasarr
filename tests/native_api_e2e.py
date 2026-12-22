# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""End-to-end harness for the native API.

Runs Quasarr's real HTTP application (routes, authentication, database,
release IDs, package tracking, CAPTCHA page endpoints) on a local port. Only
the two outside systems are simulated:

* JDownloader: an in-process device that keeps link grabber and download
  lists and finishes each download a few seconds after it starts.
* Sources: one source "XX" whose releases live on ``.invalid`` hosts.
  Releases whose title contains "CAPTCHA" come back behind a protected
  link and wait for a CAPTCHA; all others resolve to direct links.

Nothing here contacts a real source, hoster or JDownloader account.

Usage:
    uv run python -X utf8 tests/native_api_e2e.py serve --port 18080
    uv run python -X utf8 tests/native_api_e2e.py measure

``serve`` prints the API key and keeps running, so Sonarr or Radarr can be
pointed at it. ``measure`` runs the same client flows through the legacy
Newznab/SABnzbd emulation and through the native API and prints request
counts, bytes, latency and JDownloader API calls for each.
"""

import argparse
import base64
import itertools
import json
import os
import statistics
import sys
import tempfile
import threading
import time
import zlib
from collections import Counter
from contextlib import ExitStack
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402
from waitress.server import create_server  # noqa: E402

from quasarr.providers import shared_state  # noqa: E402
from quasarr.providers.myjd_api import Jddevice  # noqa: E402
from quasarr.providers.utils import generate_download_link  # noqa: E402
from quasarr.storage.config import Config  # noqa: E402
from quasarr.storage.sqlite_database import DataBase  # noqa: E402

SOURCE_KEY = "xx"
DOWNLOAD_SECONDS = 4.0
SIZE_MB = 64
SONARR_AGENT = "Sonarr/4.0.0.0 (e2e harness)"
RADARR_AGENT = "Radarr/6.0.0.0 (e2e harness)"


# -----------------------------------------------------------------------------
# Simulated JDownloader
# -----------------------------------------------------------------------------


class _Section:
    def __init__(self, device, name):
        self._device = device
        self._name = name

    def _count(self, method):
        self._device.calls[f"{self._name}.{method}"] += 1


class _LinkGrabber(_Section):
    def add_links(self, params=None, *args, **kwargs):
        self._count("add_links")
        for entry in params or []:
            self._device.add_package(entry)
        return {"id": next(self._device.ids)}

    def query_packages(self, *args, **kwargs):
        self._count("query_packages")
        return self._device.grabber_packages()

    def query_links(self, *args, **kwargs):
        self._count("query_links")
        return self._device.links_of(self._device.grabber)

    def is_collecting(self, *args, **kwargs):
        self._count("is_collecting")
        return False

    def move_to_downloadlist(self, link_ids, package_ids, *args, **kwargs):
        self._count("move_to_downloadlist")
        self._device.start(package_ids)
        return True

    def remove_links(self, link_ids=None, package_ids=None, *args, **kwargs):
        self._count("remove_links")
        self._device.remove(self._device.grabber, package_ids or [])
        return True

    def cleanup(self, *args, **kwargs):
        self._count("cleanup")
        package_ids = args[4] if len(args) > 4 else kwargs.get("package_ids", [])
        if len(args) > 2 and args[2] == "SELECTED" and args[0] != "DELETE_OFFLINE":
            self._device.remove(self._device.grabber, package_ids or [])
        return True


class _Downloads(_Section):
    def query_packages(self, *args, **kwargs):
        self._count("query_packages")
        return self._device.download_packages()

    def query_links(self, *args, **kwargs):
        self._count("query_links")
        return self._device.links_of(self._device.downloading)

    def remove_links(self, link_ids=None, package_ids=None, *args, **kwargs):
        self._count("remove_links")
        self._device.remove(self._device.downloading, package_ids or [])
        return True

    def cleanup(self, *args, **kwargs):
        self._count("cleanup")
        package_ids = args[4] if len(args) > 4 else kwargs.get("package_ids", [])
        self._device.remove(self._device.downloading, package_ids or [])
        return True


class _Controller(_Section):
    def get_current_state(self, *args, **kwargs):
        self._count("get_current_state")
        return "RUNNING"

    def start_downloads(self, *args, **kwargs):
        self._count("start_downloads")
        return True


class _Extraction(_Section):
    def get_archive_info(self, *args, **kwargs):
        self._count("get_archive_info")
        return []


class _Config(_Section):
    def get(self, *args, **kwargs):
        self._count("get")
        return None

    def set(self, *args, **kwargs):
        self._count("set")
        return True


class _Update(_Section):
    def update_available(self, *args, **kwargs):
        self._count("update_available")
        return False

    def restart_and_update(self, *args, **kwargs):
        self._count("restart_and_update")
        return True


class FakeDevice(Jddevice):
    """Holds JDownloader packages in memory; no network access."""

    def __init__(self, download_seconds=DOWNLOAD_SECONDS):
        # Jddevice.__init__ needs a MyJDownloader session; none is used here.
        self.calls = Counter()
        self.ids = itertools.count(1000)
        self.lock = threading.RLock()
        self.grabber = {}
        self.downloading = {}
        self.download_seconds = download_seconds
        self.linkgrabber = _LinkGrabber(self, "linkgrabber")
        self.downloads = _Downloads(self, "downloads")
        self.downloadcontroller = _Controller(self, "downloadcontroller")
        self.extraction = _Extraction(self, "extraction")
        self.config = _Config(self, "config")
        self.update = _Update(self, "update")
        self.name = "e2e-simulated-jdownloader"

    def add_package(self, entry):
        with self.lock:
            uuid = next(self.ids)
            links = []
            for url in json.loads(entry.get("links") or "[]"):
                links.append(
                    {
                        "uuid": next(self.ids),
                        "packageUUID": uuid,
                        "name": url.rsplit("/", 1)[-1] + ".mkv",
                        "url": url,
                        "comment": entry.get("comment"),
                        "availability": "ONLINE",
                        "bytesTotal": SIZE_MB * 1024 * 1024,
                    }
                )
            self.grabber[uuid] = {
                "uuid": uuid,
                "name": entry.get("packageName"),
                "comment": entry.get("comment"),
                "links": links,
                "started": None,
            }

    def start(self, package_ids):
        with self.lock:
            for uuid in package_ids:
                package = self.grabber.pop(uuid, None)
                if package:
                    package["started"] = time.monotonic()
                    self.downloading[uuid] = package

    def remove(self, table, package_ids):
        with self.lock:
            for uuid in package_ids:
                table.pop(uuid, None)

    def _progress(self, package):
        total = sum(link["bytesTotal"] for link in package["links"])
        elapsed = time.monotonic() - package["started"]
        fraction = min(1.0, elapsed / self.download_seconds)
        loaded = int(total * fraction)
        remaining = max(0, int(self.download_seconds - elapsed))
        return total, loaded, fraction >= 1.0, remaining

    def grabber_packages(self):
        with self.lock:
            return [
                {
                    "uuid": p["uuid"],
                    "name": p["name"],
                    "comment": p["comment"],
                    "bytesTotal": sum(link["bytesTotal"] for link in p["links"]),
                    "saveTo": f"/downloads/Quasarr/{p['name']}",
                    "childCount": len(p["links"]),
                }
                for p in self.grabber.values()
            ]

    def download_packages(self):
        with self.lock:
            result = []
            for p in self.downloading.values():
                total, loaded, finished, remaining = self._progress(p)
                package = {
                    "uuid": p["uuid"],
                    "name": p["name"],
                    "comment": p["comment"],
                    "bytesTotal": total,
                    "bytesLoaded": loaded,
                    "finished": finished,
                    "saveTo": f"/downloads/Quasarr/{p['name']}",
                    "status": "Finished" if finished else "Downloading",
                    "running": not finished,
                }
                if not finished:
                    package["eta"] = remaining
                result.append(package)
            return result

    def links_of(self, table):
        with self.lock:
            result = []
            for p in table.values():
                finished = False
                fraction = 0.0
                if p["started"] is not None:
                    _, _, finished, _ = self._progress(p)
                    fraction = min(
                        1.0, (time.monotonic() - p["started"]) / self.download_seconds
                    )
                for link in p["links"]:
                    item = dict(link)
                    item["bytesLoaded"] = int(link["bytesTotal"] * fraction)
                    item["finished"] = finished
                    item["status"] = "Finished" if finished else ""
                    result.append(item)
            return result


# -----------------------------------------------------------------------------
# Simulated source "XX"
# -----------------------------------------------------------------------------

RELEASES = [
    ("Synthetic.Show.S01E01.German.1080p.WEB.h264-GRP", "tt0000001", "tv"),
    ("Synthetic.Show.S01E02.CAPTCHA.German.1080p.WEB.h264-GRP", "tt0000001", "tv"),
    ("Synthetic.Movie.2024.German.1080p.WEB.h264-GRP", "tt0000002", "movies"),
    ("Synthetic.Movie.2024.CAPTCHA.German.720p.WEB.h264-GRP", "tt0000002", "movies"),
]


class FakeSource:
    """Download side of source XX: protected links for CAPTCHA releases."""

    def get_download_links(self, shared_state_, url, mirrors, title, password):
        number = url.rstrip("/").rsplit("/", 1)[-1]
        if "CAPTCHA" in title:
            return {
                "links": [[f"https://filecrypt.invalid/Container/{number}.html", "xx"]]
            }
        return {"links": [[f"https://hoster.invalid/file/{number}", "xx"]]}

    def get_package_identity(self, url):
        return None


def fake_search(
    shared_state_,
    request_from,
    search_category,
    imdb_id="",
    search_phrase="",
    season=None,
    episode=None,
    offset=0,
    limit=1000,
    deadline=None,
):
    category = str(search_category)
    found = []
    for number, (title, release_imdb, kind) in enumerate(RELEASES, start=1):
        if kind == "tv" and not category.startswith("5"):
            continue
        if kind == "movies" and not category.startswith("2"):
            continue
        if imdb_id and imdb_id.lstrip("t") != release_imdb.lstrip("t"):
            continue
        source_url = f"https://xx.invalid/release/{number}"
        found.append(
            {
                "details": {
                    "title": title,
                    "hostname": SOURCE_KEY,
                    "imdb_id": release_imdb,
                    "link": generate_download_link(
                        shared_state_,
                        title,
                        source_url,
                        SIZE_MB,
                        "synthetic-password",
                        release_imdb,
                        SOURCE_KEY,
                    ),
                    "size": SIZE_MB * 1024 * 1024,
                    "date": "Mon, 01 Jan 2024 10:00:00 +0000",
                    "source": source_url,
                },
                "type": "protected",
            }
        )
    return found[offset : offset + limit]


# -----------------------------------------------------------------------------
# Server
# -----------------------------------------------------------------------------


class Harness:
    def __init__(self, port, data_dir=None, download_seconds=DOWNLOAD_SECONDS):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.data_dir = data_dir or tempfile.mkdtemp(prefix="quasarr-e2e-")
        self.device = FakeDevice(download_seconds)
        self.stack = ExitStack()
        self.server = None
        self.api_key = None

    def start(self):
        os.environ.pop("USER", None)
        os.environ.pop("PASS", None)
        shared_state.set_state({}, threading.RLock())
        shared_state.set_connection_info(self.base, self.base, self.port)
        shared_state.set_files(self.data_dir)
        shared_state.update("config", Config)
        shared_state.update("database", DataBase)
        shared_state.update("started_at", time.time())
        shared_state.update("sites", [SOURCE_KEY.upper()])
        shared_state.update("user_agent", "e2e-harness")
        shared_state.update("helper_active", False)
        shared_state.update("device", self.device)
        Config("Downloader").save("backend", "jdownloader")
        if not Config("API").get("key"):
            Config("API").save("key", os.urandom(32).hex())
        self.api_key = Config("API").get("key")

        sources = {SOURCE_KEY: FakeSource()}
        for target in (
            "quasarr.downloads.get_download_sources",
            "quasarr.api.native.get_download_sources",
        ):
            self.stack.enter_context(mock.patch(target, return_value=sources))
        for target in (
            "quasarr.api.native.get_search_results",
            "quasarr.api.arr.get_search_results",
        ):
            self.stack.enter_context(mock.patch(target, side_effect=fake_search))
        # Quasarr normally needs Sonarr/Radarr connected in its settings to
        # look up titles for sources; the simulated source needs no lookup.
        self.stack.enter_context(
            mock.patch("quasarr.api.native._search_ready", return_value=True)
        )

        from quasarr.api import create_app

        app = create_app()
        self.server = create_server(app, host="127.0.0.1", port=self.port, threads=8)
        threading.Thread(target=self.server.run, daemon=True).start()
        for _ in range(50):
            try:
                requests.get(self.base + "/api/v1/health", timeout=1)
                break
            except requests.ConnectionError:
                time.sleep(0.1)
        return self

    def stop(self):
        if self.server:
            self.server.close()
        self.stack.close()

    def solve_captcha(self, package_id, number):
        """Submit decrypted links the way the CAPTCHA userscript does."""
        links = f"hoster.invalid/file/{number}".encode()
        compressor = zlib.compressobj(wbits=-15)
        raw = compressor.compress(links) + compressor.flush()
        payload = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        return requests.get(
            self.base + "/captcha/quick-transfer",
            params={"pkg_id": package_id, "links": payload},
            timeout=30,
        )


# -----------------------------------------------------------------------------
# Measurements
# -----------------------------------------------------------------------------


class Client:
    """Counts requests and response bytes like an *arr client would see them."""

    def __init__(self, harness, agent):
        self.harness = harness
        self.session = requests.Session()
        self.session.headers["User-Agent"] = agent
        self.requests = 0
        self.bytes = 0
        self.seconds = 0.0

    def call(self, method, path, **kwargs):
        url = path if path.startswith("http") else self.harness.base + path
        started = time.perf_counter()
        kwargs.setdefault("timeout", 60)
        response = self.session.request(method, url, **kwargs)
        self.seconds += time.perf_counter() - started
        self.requests += 1
        self.bytes += len(response.content)
        return response

    def native(self, method, path, **kwargs):
        headers = kwargs.pop("headers", {})
        headers["X-Api-Key"] = self.harness.api_key
        return self.call(method, "/api/v1" + path, headers=headers, **kwargs)

    def legacy(self, params, **kwargs):
        params = dict(params, apikey=self.harness.api_key)
        return self.call("GET", "/api", params=params, **kwargs)


def _jd_calls(device, before):
    return sum((device.calls - before).values())


def _legacy_grab(client, link):
    nzb = client.call("GET", link)
    added = client.call(
        "POST",
        "/api",
        params={
            "mode": "addfile",
            "cat": "tv",
            "apikey": client.harness.api_key,
        },
        files={"name": ("release.nzb", nzb.content, "application/x-nzb")},
    )
    return added.json()["nzo_ids"][0]


def _legacy_items(client):
    queue = client.legacy({"mode": "queue", "output": "json"}).json()
    history = client.legacy({"mode": "history", "output": "json"}).json()
    return queue["queue"]["slots"] + history["history"]["slots"]


def _wait(predicate, timeout=30, step=0.25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    raise TimeoutError("condition not reached")


def _measure(label, func, harness, repeat=1):
    results = []
    for _ in range(repeat):
        client = Client(harness, SONARR_AGENT)
        before = Counter(harness.device.calls)
        func(client)
        results.append(
            (
                client.requests,
                client.bytes,
                client.seconds * 1000,
                _jd_calls(harness.device, before),
            )
        )
    requests_, bytes_, millis, jd = zip(*results, strict=True)
    return {
        "scenario": label,
        "requests": statistics.median(requests_),
        "response_bytes": statistics.median(bytes_),
        "latency_ms_median": round(statistics.median(millis), 1),
        "jd_api_calls": statistics.median(jd),
        "runs": repeat,
    }


def run_measurements(port):
    import xml.etree.ElementTree as ET

    harness = Harness(port, download_seconds=2.0).start()
    rows = []
    checks = []
    try:
        # --- search ---------------------------------------------------------
        def legacy_search(client):
            response = client.legacy(
                {"t": "tvsearch", "imdbid": "0000001", "cat": "5000"}
            )
            assert response.status_code == 200, response.text

        def native_search(client):
            response = client.native(
                "GET", "/releases", params={"category": 5000, "imdb_id": "tt0000001"}
            )
            assert response.status_code == 200, response.text

        rows.append(_measure("search (legacy Newznab)", legacy_search, harness, 20))
        rows.append(_measure("search (native)", native_search, harness, 20))

        client = Client(harness, SONARR_AGENT)
        xml = client.legacy({"t": "tvsearch", "imdbid": "0000001", "cat": "5000"}).text
        legacy_titles = [i.findtext("title") for i in ET.fromstring(xml).iter("item")]
        legacy_links = [i.findtext("link") for i in ET.fromstring(xml).iter("item")]
        native_items = client.native(
            "GET", "/releases", params={"category": 5000, "imdb_id": "tt0000001"}
        ).json()["items"]
        checks.append(("legacy search titles", legacy_titles))
        checks.append(("native search titles", [i["title"] for i in native_items]))

        # --- grab -----------------------------------------------------------
        direct = next(i for i in native_items if "CAPTCHA" not in i["title"])
        captcha = next(i for i in native_items if "CAPTCHA" in i["title"])
        direct_link = next(link for link in legacy_links if link)

        grabbed = {}

        def legacy_grab(client):
            grabbed["legacy"] = _legacy_grab(client, direct_link)

        rows.append(_measure("grab (legacy NZB + addfile)", legacy_grab, harness))
        client = Client(harness, SONARR_AGENT)
        client.legacy({"mode": "queue", "name": "delete", "value": grabbed["legacy"]})
        client.legacy({"mode": "history", "name": "delete", "value": grabbed["legacy"]})
        time.sleep(2.2)

        def native_grab(client):
            response = client.native(
                "POST",
                "/downloads",
                json={"release_id": direct["id"], "download_category": "tv"},
            )
            assert response.status_code == 201, response.text
            grabbed["native"] = response.json()["download"]["id"]

        rows.append(_measure("grab (native)", native_grab, harness))
        checks.append(
            (
                "legacy and native grab create the same package id",
                grabbed["legacy"] == grabbed["native"],
            )
        )

        def native_grab_again(client):
            response = client.native(
                "POST",
                "/downloads",
                json={"release_id": direct["id"], "download_category": "tv"},
            )
            assert response.status_code == 200, response.text
            assert response.json()["created"] is False

        rows.append(
            _measure("repeat grab (native, idempotent)", native_grab_again, harness)
        )

        # --- CAPTCHA lifecycle ---------------------------------------------
        client = Client(harness, SONARR_AGENT)
        created = client.native(
            "POST",
            "/downloads",
            json={"release_id": captcha["id"], "download_category": "tv"},
        ).json()["download"]
        captcha_id = created["id"]
        timeline = [created["state"]]
        legacy_slot = next(
            s for s in _legacy_items(client) if s.get("nzo_id") == captcha_id
        )
        checks.append(("legacy queue name while waiting", legacy_slot["filename"]))
        checks.append(("legacy queue status while waiting", legacy_slot["status"]))
        checks.append(("native state after grab", created["state"]))
        checks.append(
            (
                "native interaction",
                {
                    k: created["interaction"].get(k)
                    for k in ("type", "automatic_solving")
                },
            )
        )
        number = (
            RELEASES.index(next(r for r in RELEASES if r[0] == captcha["title"])) + 1
        )
        solved = harness.solve_captcha(captcha_id, number)
        checks.append(("CAPTCHA quick-transfer HTTP status", solved.status_code))

        def state():
            time.sleep(2.1)
            item = client.native("GET", f"/downloads/{captcha_id}").json()["download"]
            if not timeline or timeline[-1] != item["state"]:
                timeline.append(item["state"])
            return item["state"] == "completed" and item

        completed = _wait(state, timeout=30, step=0)
        checks.append(("native state timeline", timeline))
        checks.append(("native completed output_path", completed.get("output_path")))
        checks.append(("native import_ready", completed.get("import_ready")))

        # --- monitoring -----------------------------------------------------
        def legacy_poll(client):
            time.sleep(2.1)  # past the native snapshot cache, like a real poll
            _legacy_items(client)

        def native_poll(client):
            time.sleep(2.1)
            response = client.native("GET", "/downloads", params={"category": "tv"})
            assert response.status_code == 200

        rows.append(
            _measure("monitor poll (legacy queue + history)", legacy_poll, harness, 10)
        )
        rows.append(_measure("monitor poll (native)", native_poll, harness, 10))

        def native_conditional(client):
            first = client.native("GET", "/downloads", params={"category": "tv"})
            etag = first.headers["ETag"]
            client.requests = client.bytes = 0
            client.seconds = 0.0
            again = client.native(
                "GET",
                "/downloads",
                params={"category": "tv"},
                headers={"If-None-Match": etag},
            )
            assert again.status_code == 304, again.status_code

        rows.append(
            _measure(
                "unchanged poll with ETag (native, 304)",
                native_conditional,
                harness,
                10,
            )
        )

        def two_clients_legacy(client):
            time.sleep(2.1)
            other = Client(harness, RADARR_AGENT)
            threads = [
                threading.Thread(target=_legacy_items, args=(c,))
                for c in (client, other)
            ]
            [t.start() for t in threads]
            [t.join() for t in threads]
            client.requests += other.requests
            client.bytes += other.bytes

        def two_clients_native(client):
            time.sleep(2.1)
            other = Client(harness, RADARR_AGENT)

            def poll(c, category):
                c.native("GET", "/downloads", params={"category": category})

            threads = [
                threading.Thread(target=poll, args=(client, "tv")),
                threading.Thread(target=poll, args=(other, "movies")),
            ]
            [t.start() for t in threads]
            [t.join() for t in threads]
            client.requests += other.requests
            client.bytes += other.bytes

        # --- JDownloader disconnected --------------------------------------
        client = Client(harness, SONARR_AGENT)
        time.sleep(2.1)
        before_native = client.native("GET", "/downloads").json()["total"]
        shared_state.update("device", False)
        try:
            time.sleep(2.1)
            # The legacy queue keeps its original behavior: it waits for
            # JDownloader to come back. Probe it with a short timeout.
            started = time.perf_counter()
            try:
                client.legacy({"mode": "queue", "output": "json"}, timeout=5)
                legacy_result = "answered"
            except requests.exceptions.Timeout:
                legacy_result = "waits for JDownloader (unchanged)"
            legacy_ms = (time.perf_counter() - started) * 1000
            started = time.perf_counter()
            during = client.native("GET", "/downloads")
            native_ms = (time.perf_counter() - started) * 1000
            grab = client.native(
                "POST",
                "/downloads",
                json={"release_id": direct["id"], "download_category": "tv"},
            )
        finally:
            shared_state.update("device", harness.device)
        checks.append(
            (
                "JD disconnected: legacy queue",
                (legacy_result, f"{legacy_ms:.0f} ms"),
            )
        )
        checks.append(
            (
                "JD disconnected: native list",
                (
                    during.status_code,
                    during.json()["total"] == before_native,
                    during.json()["downloader_connected"],
                    f"{native_ms:.0f} ms",
                ),
            )
        )
        checks.append(
            (
                "JD disconnected: native grab",
                (grab.status_code, grab.json()["error"]["code"]),
            )
        )

        rows.append(
            _measure(
                "Sonarr + Radarr poll together (legacy)",
                two_clients_legacy,
                harness,
                10,
            )
        )
        rows.append(
            _measure(
                "Sonarr + Radarr poll together (native)",
                two_clients_native,
                harness,
                10,
            )
        )
    finally:
        harness.stop()

    return rows, checks


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run until interrupted")
    serve.add_argument("--port", type=int, default=18080)
    serve.add_argument("--data", help="data folder (default: new temp folder)")
    serve.add_argument("--download-seconds", type=float, default=DOWNLOAD_SECONDS)
    measure = sub.add_parser("measure", help="compare legacy and native flows")
    measure.add_argument("--port", type=int, default=18081)
    measure.add_argument("--json", action="store_true", help="print JSON")
    args = parser.parse_args()

    if args.command == "serve":
        harness = Harness(args.port, args.data, args.download_seconds).start()
        print(json.dumps({"url": harness.base, "api_key": harness.api_key}), flush=True)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            harness.stop()
        return

    rows, checks = run_measurements(args.port)
    if args.json:
        print(json.dumps({"measurements": rows, "checks": checks}, indent=2))
        return
    header = f"{'scenario':48} {'req':>4} {'bytes':>8} {'ms':>8} {'JD calls':>9}"
    print(header)
    print("-" * len(header))
    for row in rows:
        print(
            f"{row['scenario']:48} {row['requests']:>4} {row['response_bytes']:>8} "
            f"{row['latency_ms_median']:>8} {row['jd_api_calls']:>9}"
        )
    print()
    for name, value in checks:
        print(f"{name}: {value}")


if __name__ == "__main__":
    main()
