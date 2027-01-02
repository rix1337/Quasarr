# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import json
import unittest
from base64 import urlsafe_b64encode
from datetime import datetime, timezone
from io import BytesIO
from unittest import mock
from wsgiref.util import setup_testing_defaults

from bottle import Bottle

import quasarr.api.native as native_api
import quasarr.downloads as native_api_downloads_module
from quasarr.api import create_app
from quasarr.api.native import downloads as native_downloads
from quasarr.api.native import releases as native_releases
from quasarr.api.native import setup_native_routes
from quasarr.api.native.downloads import serialize_record
from quasarr.downloads.backends import jd_connection
from quasarr.providers import shared_state as shared_state_module
from quasarr.providers.utils import generate_download_link, parse_payload
from quasarr.storage.publish_dates import EstimatedDate

SECRET = bytes(range(64))
PACKAGE_ID = "Quasarr_tv_" + "a" * 32
OTHER_ID = "Quasarr_movies_" + "b" * 32


class FakeDB:
    def __init__(self):
        self.rows = {}

    def retrieve(self, key):
        return self.rows.get(key)

    def retrieve_all_titles(self):
        return list(self.rows.items())

    def update_store(self, key, value):
        self.rows[key] = value

    store = update_store

    def delete(self, key):
        self.rows.pop(key, None)

    def count_keys(self):
        return len(self.rows)


class FakeSharedState:
    def __init__(self, values=None):
        self.dbs = {}
        self.values = {
            "external_address": "http://quasarr.invalid:8080",
            "internal_address": "http://quasarr.invalid:8080",
            "device": object(),
        }
        self.values.update(values or {})

    def get_db(self, table):
        return self.dbs.setdefault(table, FakeDB())


def call(app, method, path, query="", headers=None, body=None):
    raw = json.dumps(body).encode() if body is not None else b""
    environ = {}
    setup_testing_defaults(environ)
    environ.update(
        {
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "wsgi.input": BytesIO(raw),
            "CONTENT_LENGTH": str(len(raw)),
        }
    )
    if body is not None:
        environ["CONTENT_TYPE"] = "application/json"
    for key, value in (headers or {}).items():
        environ["HTTP_" + key.upper().replace("-", "_")] = value
    captured = {}

    def start_response(status, response_headers, exc_info=None):
        captured["status"] = int(status.split()[0])
        captured["headers"] = {k.lower(): v for k, v in response_headers}

    text = b"".join(app(environ, start_response)).decode()
    payload = json.loads(text) if text else None
    return captured["status"], captured["headers"], payload


def search_release(
    title="Synthetic.Show.S01E01.German.1080p.WEB.x264-GRP",
    size_mb=1024,
    date="Mon, 01 Jan 2024 10:00:00 +0000",
    password="synthetic-password",
    source_key="xx",
):
    state = FakeSharedState()
    with mock.patch(
        "quasarr.providers.utils.Config",
        return_value=mock.Mock(get=mock.Mock(return_value="key")),
    ):
        link = generate_download_link(
            state,
            title,
            "https://source.invalid/release/1",
            size_mb,
            password,
            "tt0000001",
            source_key,
        )
    return {
        "details": {
            "title": title,
            "hostname": source_key,
            "imdb_id": "tt0000001",
            "link": link,
            "size": size_mb * 1024 * 1024,
            "date": date,
            "source": "https://source.invalid/release/1",
        },
        "type": "protected",
    }


class NativeTestCase(unittest.TestCase):
    def setUp(self):
        self.state = FakeSharedState()
        patches = [
            mock.patch(
                "quasarr.api.native.releases.native_release_secret",
                return_value=SECRET,
            ),
            mock.patch(
                "quasarr.downloads.backends.config.selected_backend",
                return_value="jdownloader",
            ),
            mock.patch("quasarr.api.native.shared_state", self.state),
            mock.patch("quasarr.api.native.downloads.shared_state", self.state),
            mock.patch(
                "quasarr.api.native.downloads.get_download_category_from_package_id",
                side_effect=lambda package_id, _=None: str(package_id).split("_")[1],
            ),
            mock.patch("quasarr.downloads.download_category_exists", return_value=True),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        from quasarr.api.native import downloads

        downloads.invalidate_snapshot()
        self.app = Bottle()
        setup_native_routes(self.app)


class ReleaseIdTests(NativeTestCase):
    reference = {
        "source_key": "xx",
        "url": "https://source.invalid/release/1",
        "title": "Synthetic.Movie.2024.1080p.WEB.x264-GRP",
        "size_mb": "2048",
        "password": "synthetic-password",
        "imdb_id": "tt0000001",
    }

    def test_release_id_round_trips_and_is_stable(self):
        first = native_releases.encode_release_id(self.reference)
        second = native_releases.encode_release_id(dict(self.reference))
        self.assertEqual(first, second)
        self.assertTrue(first.startswith("r1."))
        self.assertEqual(self.reference, native_releases.decode_release_id(first))

    def test_release_id_hides_source_url_and_password(self):
        release_id = native_releases.encode_release_id(self.reference)
        self.assertNotIn("source.invalid", release_id)
        self.assertNotIn("synthetic-password", release_id)
        decoded = native_releases._b64decode(release_id[3:])
        self.assertNotIn(b"source.invalid", decoded)

    def test_tampered_or_foreign_release_id_is_rejected(self):
        release_id = native_releases.encode_release_id(self.reference)
        tampered = release_id[:-2] + ("A" if release_id[-2] != "A" else "B") + "A"
        for candidate in (tampered, "r1.AAAA", "nonsense", "", None):
            with self.assertRaises(native_releases.InvalidReleaseId):
                native_releases.decode_release_id(candidate)
        with mock.patch(
            "quasarr.api.native.releases.native_release_secret",
            return_value=bytes(64),
        ):
            with self.assertRaises(native_releases.InvalidReleaseId):
                native_releases.decode_release_id(release_id)


class ReleaseSerializationTests(NativeTestCase):
    def test_a_title_may_contain_the_payload_separator(self):
        def payload(title, url="https://source.invalid/a", password="pw"):
            text = f"{title}|{url}|700|{password}|tt0000001|xx"
            return urlsafe_b64encode(text.encode()).decode()

        reference = parse_payload(payload("Synthetic Novel | Part 2 | Extra"))
        self.assertEqual("Synthetic Novel | Part 2 | Extra", reference["title"])
        self.assertEqual("https://source.invalid/a", reference["url"])
        self.assertEqual(
            ("700", "pw", "tt0000001", "xx"),
            tuple(
                reference[k] for k in ("size_mb", "password", "imdb_id", "source_key")
            ),
        )
        with self.assertRaises(ValueError):
            parse_payload(payload("Synthetic", password="a|b"))

    def test_original_title_is_preserved_without_operational_markers(self):
        release = search_release(title="Synthetic.Show.S01E01.1080p.WEB-GRP *mirror*")
        item = native_releases.serialize_release(
            release, {"id": 5000, "name": "TV"}, {}
        )
        self.assertEqual("Synthetic.Show.S01E01.1080p.WEB-GRP", item["title"])
        self.assertNotIn("[", item["title"])
        self.assertEqual({"key": "xx", "language": None}, item["source"])
        self.assertEqual({"id": 5000, "name": "TV"}, item["category"])

    def test_known_metadata_is_typed(self):
        item = native_releases.serialize_release(
            search_release(), {"id": 5000, "name": "TV"}, {}
        )
        self.assertEqual(1024 * 1024 * 1024, item["size_bytes"])
        self.assertEqual("2024-01-01T10:00:00Z", item["published_at"])
        self.assertFalse(item["published_at_estimated"])
        self.assertEqual("tt0000001", item["imdb_id"])
        self.assertTrue(item["download"]["archive_password_known"])
        self.assertFalse(item["download"]["interaction_known"])
        self.assertEqual([], item["warnings"])
        self.assertNotIn("source.invalid", json.dumps(item))
        self.assertNotIn("synthetic-password", json.dumps(item))

    def test_unknown_values_stay_unknown(self):
        release = search_release(size_mb=0)
        item = native_releases.serialize_release(release, {"id": 2000}, {})
        self.assertIsNone(item["size_bytes"])
        self.assertIn("size_unknown", item["warnings"])

    def test_missing_dates_use_the_stable_estimated_fallback(self):
        release = search_release(date="")
        with mock.patch(
            "quasarr.api.native.releases.fallback_date",
            return_value=EstimatedDate("Mon, 01 Jan 2024 10:00:00 +0000"),
        ) as fallback:
            [filled] = native_releases.with_readable_dates([release])
        item = native_releases.serialize_release(filled, {"id": 2000}, {})
        self.assertEqual("2024-01-01T10:00:00Z", item["published_at"])
        self.assertTrue(item["published_at_estimated"])
        fallback.assert_called_once()

    def test_unreadable_dates_use_the_stable_estimated_fallback(self):
        release = search_release(date="sometime last week")
        with mock.patch(
            "quasarr.api.native.releases.fallback_date",
            return_value=EstimatedDate("Mon, 01 Jan 2024 10:00:00 +0000"),
        ):
            [filled] = native_releases.with_readable_dates([release])
        item = native_releases.serialize_release(filled, {"id": 2000}, {})
        self.assertEqual("2024-01-01T10:00:00Z", item["published_at"])
        self.assertTrue(item["published_at_estimated"])

    def test_iso_dates_of_a_source_are_kept(self):
        for written, expected in (
            ("2026-12-18T23:00:00.000Z", "2026-12-18T23:00:00Z"),
            ("2026-12-09T06:07:08.000000Z", "2026-12-09T06:07:08Z"),
            ("2026-12-19T00:00:00+01:00", "2026-12-18T23:00:00Z"),
        ):
            with (
                self.subTest(written=written),
                mock.patch("quasarr.api.native.releases.fallback_date") as fallback,
            ):
                [filled] = native_releases.with_readable_dates(
                    [search_release(date=written)]
                )
                fallback.assert_not_called()
                item = native_releases.serialize_release(filled, {"id": 2000}, {})
                self.assertEqual(expected, item["published_at"])
                self.assertFalse(item["published_at_estimated"])

    def test_estimated_dates_without_a_zone_are_read_as_local_time(self):
        """Some sources estimate in this format, and it stays stored for weeks."""
        written = "2024-01-01 10:00:00"
        expected = (
            datetime.strptime(written, "%Y-%m-%d %H:%M:%S")
            .astimezone(timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        with mock.patch("quasarr.api.native.releases.fallback_date") as fallback:
            [filled] = native_releases.with_readable_dates(
                [search_release(date=EstimatedDate(written))]
            )
        fallback.assert_not_called()
        item = native_releases.serialize_release(filled, {"id": 2000}, {})
        self.assertEqual(expected, item["published_at"])
        self.assertTrue(item["published_at_estimated"])

    def test_fallback_dates_are_flagged_as_estimated(self):
        release = search_release(date=EstimatedDate("Mon, 01 Jan 2024 10:00:00 +0000"))
        item = native_releases.serialize_release(release, {"id": 2000}, {})
        self.assertTrue(item["published_at_estimated"])
        self.assertIn("published_at_estimated", item["warnings"])

    def test_source_language_comes_from_the_source(self):
        source = mock.Mock(language="de")
        item = native_releases.serialize_release(
            search_release(), {"id": 2000}, {"xx": source}
        )
        self.assertEqual("de", item["source"]["language"])


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        patcher = mock.patch("quasarr.providers.auth.Config")
        config = patcher.start()
        config.return_value.get.return_value = "synthetic-key"
        self.addCleanup(patcher.stop)

    def test_missing_api_key_is_a_json_401(self):
        status, headers, body = call(self.app, "GET", "/api/v1")
        self.assertEqual(401, status)
        self.assertIn("application/json", headers["content-type"])
        self.assertEqual("unauthorized", body["error"]["code"])

    def test_wrong_api_key_is_a_json_403(self):
        status, _, body = call(
            self.app, "GET", "/api/v1/health", headers={"X-Api-Key": "wrong"}
        )
        self.assertEqual(403, status)
        self.assertEqual("forbidden", body["error"]["code"])

    def test_every_native_route_requires_the_api_key(self):
        native = [r for r in self.app.routes if r.rule.startswith("/api/v1")]
        self.assertTrue(native)
        for route in native:
            path = route.rule.replace("<path:path>", "x").split("<")[0]
            status, _, _ = call(self.app, route.method, path)
            self.assertEqual(401, status, route.rule)

    def test_unknown_native_path_is_json_but_other_paths_keep_html(self):
        status, headers, body = call(
            self.app,
            "GET",
            "/api/v1/unknown",
            headers={"Authorization": "Bearer synthetic-key"},
        )
        self.assertEqual(404, status)
        self.assertEqual("not_found", body["error"]["code"])
        environ = {}
        setup_testing_defaults(environ)
        environ.update({"PATH_INFO": "/definitely-unknown"})
        captured = {}
        self.app(environ, lambda s, h, e=None: captured.update(h=dict(h)))
        self.assertIn("text/html", captured["h"]["Content-Type"])

    def test_api_key_in_the_url_is_refused_on_v2(self):
        status, _, body = call(
            self.app, "GET", "/api/v1/health", "apikey=synthetic-key"
        )
        self.assertEqual(401, status)
        self.assertEqual("api_key_in_query", body["error"]["code"])

    def test_wrong_method_on_a_known_path_is_405(self):
        status, _, body = call(
            self.app,
            "PUT",
            f"/api/v1/downloads/{PACKAGE_ID}",
            headers={"X-Api-Key": "synthetic-key"},
        )
        self.assertEqual(405, status)
        self.assertEqual(["DELETE", "GET"], body["error"]["details"]["allowed"])

    def test_legacy_api_keeps_its_paths_and_ddl_api_is_at_api_v1(self):
        rules = {(r.method, r.rule) for r in self.app.routes}
        self.assertIn(("GET", "/download/"), rules)
        self.assertIn(("GET", "/api"), rules)
        self.assertIn(("POST", "/api"), rules)
        # No other route may claim the first segment after /api, or it would
        # shadow the DDL API.
        self.assertFalse(any(rule.startswith("/api/<") for _, rule in rules))
        status, headers, body = call(self.app, "GET", "/api/v1", query="t=caps")
        self.assertEqual(401, status)
        self.assertEqual("1.0.0", headers["x-ddl-api-version"])
        self.assertEqual("unauthorized", body["error"]["code"])


class DiscoveryTests(NativeTestCase):
    def test_root_reports_versions_and_capabilities(self):
        status, headers, body = call(self.app, "GET", "/api/v1")
        self.assertEqual(200, status)
        self.assertEqual("1.0.0", headers["x-ddl-api-version"])
        self.assertEqual("ddl", body["api"])
        self.assertEqual("1.0.0", body["api_version"])
        self.assertEqual("Quasarr", body["server"]["name"])
        self.assertIn("version", body["server"])
        self.assertEqual(["sources"], body["extensions"])
        capabilities = body["capabilities"]
        self.assertEqual(["imdb"], capabilities["search"]["id_types"])
        self.assertIn("awaiting_interaction", capabilities["downloads"]["states"])
        self.assertTrue(capabilities["downloads"]["idempotent_create"])
        self.assertEqual(["captcha"], capabilities["interactions"]["types"])
        self.assertFalse(capabilities["interactions"]["automatic_captcha_solving"])

    def test_health_reports_jdownloader_disconnect(self):
        self.state.values["device"] = False
        with (
            mock.patch("quasarr.api.native.get_all_hostname_issues", return_value={}),
            mock.patch("quasarr.api.native.get_sources", return_value={}),
        ):
            status, _, body = call(self.app, "GET", "/api/v1/health")
        self.assertEqual(200, status)
        self.assertEqual("unavailable", body["status"])
        self.assertFalse(body["checks"]["jdownloader"]["ok"])

    def test_health_is_ok_while_some_sources_have_issues(self):
        self.state.values["device"] = True
        sources = {"aa": mock.Mock(), "bb": mock.Mock()}
        issue = {"operation": "search", "timestamp": "2024-01-01T10:00:00"}
        with (
            mock.patch(
                "quasarr.api.native.get_all_hostname_issues",
                return_value={"aa": issue},
            ),
            mock.patch("quasarr.api.native.get_sources", return_value=sources),
        ):
            _, _, body = call(self.app, "GET", "/api/v1/health")
            self.assertEqual("ok", body["status"])
            self.assertEqual(["aa"], body["checks"]["sources"]["with_issues"])
            with mock.patch(
                "quasarr.api.native.get_all_hostname_issues",
                return_value={"aa": issue, "BB": issue},
            ):
                _, _, body = call(self.app, "GET", "/api/v1/health")
            self.assertEqual("degraded", body["status"])
            self.assertEqual(["aa", "bb"], body["checks"]["sources"]["with_issues"])

    def test_source_issue_time_is_utc(self):
        source = mock.Mock(supported_categories={2000}, language="de")
        with (
            mock.patch(
                "quasarr.api.native.get_all_hostname_issues",
                return_value={
                    "aa": {"operation": "search", "timestamp": "2024-01-01T10:00:00"}
                },
            ),
            mock.patch("quasarr.api.native.get_sources", return_value={"aa": source}),
        ):
            _, _, body = call(self.app, "GET", "/api/v1/sources")
        since = body["items"][0]["issue"]["since"]
        self.assertRegex(since, r"^2024-01-01T\d\d:00:00Z$")


class SearchTests(NativeTestCase):
    def setUp(self):
        super().setUp()
        patches = [
            mock.patch(
                "quasarr.api.native.get_search_categories",
                return_value={
                    2000: {"name": "Movies"},
                    5000: {"name": "TV"},
                    7000: {"name": "Books"},
                },
            ),
            mock.patch("quasarr.api.native._search_ready", return_value=True),
            mock.patch("quasarr.api.native.get_sources", return_value={}),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def search(self, query, results=None):
        with mock.patch(
            "quasarr.api.native.get_search_results", return_value=results or []
        ) as search:
            status, _, body = call(self.app, "GET", "/api/v1/releases", query)
        return status, body, search

    def test_category_is_required_and_validated(self):
        status, body, _ = self.search("imdb_id=tt0000001")
        self.assertEqual((400, "invalid_parameter"), (status, body["error"]["code"]))
        status, body, _ = self.search("category=1234&imdb_id=tt0000001")
        self.assertEqual((400, "unknown_category"), (status, body["error"]["code"]))

    def test_invalid_search_parameters_are_rejected(self):
        for query in (
            "category=5000&imdb_id=0000001",
            "category=5000&imdb_id=tt0000001&episode=2",
            "category=5000&season=1",
            "category=2000&q=phrase",
            "category=7000&imdb_id=tt0000001",
            "category=5000&imdb_id=tt0000001&air_date=2024-13-40",
            "category=5000&imdb_id=tt0000001&absolute_episode=4&season=1",
            "category=5000&imdb_id=tt0000001&limit=abc",
        ):
            status, body, search = self.search(query)
            self.assertEqual(400, status, query)
            self.assertIn("code", body["error"])
            search.assert_not_called()

    def test_episode_search_passes_typed_parameters(self):
        release = search_release()
        status, body, search = self.search(
            "category=5000&imdb_id=tt0000001&season=1&episode=2", [release]
        )
        self.assertEqual(200, status)
        kwargs = search.call_args.kwargs
        self.assertEqual(
            ("tt0000001", 1, 2),
            (kwargs["imdb_id"], kwargs["season"], kwargs["episode"]),
        )
        self.assertEqual(1, len(body["items"]))
        item = body["items"][0]
        self.assertEqual(
            "Synthetic.Show.S01E01.German.1080p.WEB.x264-GRP", item["title"]
        )
        self.assertEqual({"id": 5000, "name": "TV"}, item["category"])
        self.assertFalse(body["has_more"])

    def test_air_date_and_absolute_episode_map_to_internal_numbering(self):
        _, _, search = self.search(
            "category=5000&imdb_id=tt0000001&air_date=2024-03-05"
        )
        self.assertEqual(2024, search.call_args.kwargs["season"])
        self.assertEqual("03/05", search.call_args.kwargs["episode"])
        _, _, search = self.search(
            "category=5000&imdb_id=tt0000001&absolute_episode=104"
        )
        self.assertIsNone(search.call_args.kwargs["season"])
        self.assertEqual(104, search.call_args.kwargs["episode"])

    def test_recent_releases_without_query_and_pagination(self):
        releases = [
            search_release(title=f"Synthetic.Movie.{i}.2024-GRP") for i in range(3)
        ]
        status, body, search = self.search("category=2000&limit=2", releases)
        self.assertEqual(200, status)
        self.assertEqual("", search.call_args.kwargs["imdb_id"])
        self.assertEqual(3, search.call_args.kwargs["limit"])
        self.assertEqual(2, len(body["items"]))
        self.assertTrue(body["has_more"])

    def test_a_feed_moves_forward_from_page_to_page(self):
        # The search returns a feed whole, whatever offset and limit it is given.
        feed = [search_release(title=f"Synthetic.Movie.{i}.2024-GRP") for i in range(5)]
        pages = []
        for offset in (0, 2, 4, 6):
            _, body, _ = self.search(f"category=2000&limit=2&offset={offset}", feed)
            titles = [item["title"].split(".")[2] for item in body["items"]]
            pages.append((titles, body["has_more"]))
        self.assertEqual(
            [(["0", "1"], True), (["2", "3"], True), (["4"], False), ([], False)],
            pages,
        )

    def test_feed_pages_of_several_categories_do_not_overlap(self):
        feeds = {
            cat: [search_release(title=f"Synthetic.{cat}.{i}-GRP") for i in range(3)]
            for cat in (2000, 7000)
        }
        titles = []
        with mock.patch(
            "quasarr.api.native.get_search_results",
            side_effect=lambda _state, _agent, cat, **_: feeds[cat],
        ):
            for offset in (0, 4):
                _, _, body = call(
                    self.app,
                    "GET",
                    "/api/v1/releases",
                    f"category=2000,7000&limit=4&offset={offset}",
                )
                titles += [item["title"] for item in body["items"]]
                self.assertEqual(offset == 0, body["has_more"])
        self.assertEqual(6, len(titles))
        self.assertEqual(6, len(set(titles)))

    def test_phrase_search_for_books(self):
        status, _, search = self.search("category=7000&q=Synthetic%20Author")
        self.assertEqual(200, status)
        self.assertEqual("Synthetic Author", search.call_args.kwargs["search_phrase"])

    def test_search_reports_missing_metadata_client(self):
        with mock.patch("quasarr.api.native._search_ready", return_value=False):
            status, body, _ = self.search("category=2000&imdb_id=tt0000001")
        self.assertEqual(503, status)
        self.assertEqual("search_unavailable", body["error"]["code"])

    def test_release_details_are_served_from_the_identifier(self):
        release_id = native_releases.encode_release_id(
            native_releases.reference_from_search_release(search_release())
        )
        status, _, body = call(self.app, "GET", f"/api/v1/releases/{release_id}")
        self.assertEqual(200, status)
        self.assertEqual(release_id, body["release"]["id"])
        self.assertEqual("xx", body["release"]["source"]["key"])
        status, _, body = call(self.app, "GET", "/api/v1/releases/r1.invalid")
        self.assertEqual((404, "release_not_found"), (status, body["error"]["code"]))


def protected_record(package_id=PACKAGE_ID, **data):
    payload = {
        "title": "Synthetic.Show.S01E01.1080p.WEB-GRP",
        "links": [
            ["https://filecrypt.cc/Container/SYNTHETIC.html", "rapidgator"],
            ["https://filecrypt.cc/Container/SYNTHETIC2.html", "ddownload"],
        ],
        "size_mb": 100,
        "password": "synthetic-password",
    }
    payload.update(data)
    return {
        "type": "protected",
        "location": "queue",
        "package_id": package_id,
        "details": {"title": payload["title"], "size_mb": payload["size_mb"]},
        "data": payload,
    }


def jd_record(kind, location="queue", error=None, package_id=PACKAGE_ID, **details):
    package = {
        "name": "Synthetic.Show.S01E01.1080p.WEB-GRP",
        "bytesTotal": 1000,
        "bytesLoaded": 250,
        "eta": 30,
        "saveTo": "/downloads/Synthetic.Show",
    }
    package.update(details)
    return {
        "type": kind,
        "location": location,
        "comment": package_id,
        "uuid": 42,
        "error": error,
        "details": package,
        "is_archive": False,
        "extraction_ok": False,
    }


class DownloadStateTests(NativeTestCase):
    def test_captcha_is_an_explicit_interaction_not_a_failure(self):
        item = serialize_record(protected_record(), {})
        self.assertEqual("awaiting_interaction", item["state"])
        self.assertEqual("link_decryption", item["stage"])
        self.assertTrue(item["interaction_required"])
        self.assertIsNone(item["error"])
        self.assertFalse(item["retryable"])
        interaction = item["interaction"]
        self.assertEqual("captcha", interaction["type"])
        self.assertEqual(
            f"http://quasarr.invalid:8080/captcha?package_id={PACKAGE_ID}",
            interaction["url"],
        )
        self.assertEqual(["filecrypt"], interaction["link_protections"])
        self.assertEqual(["ddownload", "rapidgator"], interaction["mirrors"])
        self.assertEqual("unavailable", interaction["automatic_solving"])
        self.assertFalse(item["can_continue_automatically"])
        self.assertEqual("Synthetic.Show.S01E01.1080p.WEB-GRP", item["title"])
        self.assertNotIn("synthetic-password", json.dumps(item))
        self.assertNotIn("filecrypt.cc", json.dumps(item))

    def test_automatic_solving_state(self):
        self.state.values.update({"helper_active": True, "helper_last_seen": 0})
        item = serialize_record(protected_record(), {})
        self.assertEqual("active", item["interaction"]["automatic_solving"])
        self.assertTrue(item["can_continue_automatically"])
        item = serialize_record(protected_record(disabled=True), {})
        self.assertEqual("exhausted", item["interaction"]["automatic_solving"])
        self.assertFalse(item["can_continue_automatically"])

    def test_captcha_solved_moves_to_queued(self):
        item = serialize_record(jd_record("linkgrabber"), {})
        self.assertEqual("queued", item["state"])
        self.assertFalse(item["interaction_required"])
        self.assertIsNone(item["progress"]["percent"])

    def test_downloader_states(self):
        downloading = serialize_record(jd_record("downloader"), {})
        self.assertEqual(
            ("downloading", "downloading"), (downloading["state"], downloading["stage"])
        )
        self.assertEqual(25.0, downloading["progress"]["percent"])
        self.assertEqual(30, downloading["progress"]["eta_seconds"])
        self.assertFalse(downloading["import_ready"])

        paused = serialize_record(jd_record("downloader", eta=None), {})
        self.assertEqual("paused", paused["state"])

        extracting = serialize_record(
            jd_record("downloader", bytesLoaded=1000, is_archive=True), {}
        )
        self.assertEqual(
            ("extracting", "extraction"), (extracting["state"], extracting["stage"])
        )
        self.assertFalse(extracting["import_ready"])

        completed = serialize_record(
            jd_record("downloader", location="history", bytesLoaded=1000), {}
        )
        self.assertEqual(
            ("completed", "done"), (completed["state"], completed["stage"])
        )
        self.assertTrue(completed["import_ready"])
        self.assertEqual("/downloads/Synthetic.Show", completed["output_path"])
        self.assertEqual(100.0, completed["progress"]["percent"])

    def test_failures_carry_structured_errors(self):
        failed = serialize_record(
            {
                "type": "failed",
                "location": "history",
                "comment": PACKAGE_ID,
                "uuid": PACKAGE_ID,
                "error": "No links found",
                "details": {"name": "Synthetic.Release"},
            },
            {},
        )
        self.assertEqual("failed", failed["state"])
        self.assertEqual("link_resolution_failed", failed["error"]["code"])
        self.assertEqual("No links found", failed["error"]["message"])
        self.assertFalse(failed["retryable"])
        self.assertFalse(failed["import_ready"])

        jd_failed = serialize_record(
            jd_record("downloader", location="history", error="Archive broken"),
            {PACKAGE_ID: {"release_id": "r1.x", "title": "Original.Title-GRP"}},
        )
        self.assertEqual("download_failed", jd_failed["error"]["code"])
        self.assertTrue(jd_failed["retryable"])
        self.assertEqual("Original.Title-GRP", jd_failed["title"])

    def test_foreign_jdownloader_packages_are_not_listed(self):
        self.assertIsNone(
            serialize_record(jd_record("downloader", package_id=None), {})
        )
        self.assertIsNone(
            serialize_record(jd_record("downloader", package_id="user-package"), {})
        )


class DownloadEndpointTests(NativeTestCase):
    def setUp(self):
        super().setUp()
        native_downloads._pending.clear()
        self.addCleanup(native_downloads._pending.clear)
        self.reference = native_releases.reference_from_search_release(search_release())
        self.release_id = native_releases.encode_release_id(self.reference)
        self.records = []
        patcher = mock.patch(
            "quasarr.api.native.downloads.collect_packages",
            side_effect=lambda _state, **_kwargs: {"packages": list(self.records)},
        )
        self.collect = patcher.start()
        self.addCleanup(patcher.stop)
        for target, value in (
            ("quasarr.api.native.get_download_sources", {}),
            ("quasarr.api.native.download_category_exists", True),
        ):
            patcher = mock.patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def grab(self, body=None, exists=False, result=None):
        result = result or {"success": True, "title": self.reference["title"]}
        with (
            mock.patch(
                "quasarr.api.native.download",
                side_effect=lambda *args, **kwargs: {
                    "package_id": kwargs["checked_package_id"],
                    **result,
                },
            ) as download,
        ):
            response = call(
                self.app,
                "POST",
                "/api/v1/downloads",
                headers={"User-Agent": "Sonarr/4.0.0.0"},
                body=body if body is not None else {"release_id": self.release_id},
            )
        return response, download

    def test_grab_creates_a_download_and_records_its_origin(self):
        (status, headers, body), download = self.grab()
        self.assertEqual(201, status)
        self.assertTrue(body["created"])
        item = body["download"]
        self.assertEqual("queued", item["state"])
        self.assertEqual(self.release_id, item["release_id"])
        self.assertEqual(f"/api/v1/downloads/{item['id']}", headers["location"])
        args = download.call_args.args
        self.assertEqual("Sonarr/4.0.0.0", args[1])
        self.assertEqual("https://source.invalid/release/1", args[4])
        self.assertEqual("synthetic-password", args[6])
        self.assertEqual("xx", args[8])
        origin = json.loads(self.state.get_db("native_downloads").retrieve(item["id"]))
        self.assertEqual(self.release_id, origin["release_id"])
        self.assertTrue(item["id"].startswith("Quasarr_tv_"))

    def test_grab_is_idempotent(self):
        (status, _, body), _ = self.grab()
        package_id = body["download"]["id"]
        self.records = [jd_record("downloader", package_id=package_id)]
        (status, _, body), download = self.grab(exists=True)
        self.assertEqual(200, status)
        self.assertFalse(body["created"])
        self.assertEqual("downloading", body["download"]["state"])
        download.assert_not_called()

    def test_grab_reports_captcha_requirement(self):
        def protect(*args, **kwargs):
            self.state.get_db("protected").update_store(
                kwargs["checked_package_id"],
                json.dumps(protected_record()["data"]),
            )
            return {
                "package_id": kwargs["checked_package_id"],
                "success": True,
                "title": self.reference["title"],
            }

        with (
            mock.patch("quasarr.api.native.download", side_effect=protect),
        ):
            status, _, body = call(
                self.app,
                "POST",
                "/api/v1/downloads",
                body={"release_id": self.release_id},
                headers={"User-Agent": "Sonarr/4"},
            )
        self.assertEqual(201, status)
        self.assertEqual("awaiting_interaction", body["download"]["state"])
        self.assertEqual("captcha", body["download"]["interaction"]["type"])

    def test_grab_reports_failure_without_raising(self):
        def failing(*args, **kwargs):
            self.state.get_db("failed").store(
                kwargs["checked_package_id"],
                json.dumps(json.dumps({"title": "x", "error": "No links found"})),
            )
            return {
                "package_id": kwargs["checked_package_id"],
                "success": True,
                "failed": True,
                "title": "x",
            }

        with (
            mock.patch("quasarr.api.native.download", side_effect=failing),
        ):
            status, _, body = call(
                self.app,
                "POST",
                "/api/v1/downloads",
                body={"release_id": self.release_id},
            )
        self.assertEqual(201, status)
        self.assertEqual("failed", body["download"]["state"])
        self.assertEqual("No links found", body["download"]["error"]["message"])
        self.assertTrue(body["download"]["retryable"])

    def test_grab_validation(self):
        (status, _, body), download = self.grab(body={})
        self.assertEqual((400, "invalid_body"), (status, body["error"]["code"]))
        (status, _, body), _ = self.grab(body={"release_id": "r1.forged"})
        self.assertEqual((404, "release_not_found"), (status, body["error"]["code"]))
        with mock.patch(
            "quasarr.api.native.download_category_exists", return_value=False
        ):
            (status, _, body), _ = self.grab(
                body={"release_id": self.release_id, "download_category": "nope"}
            )
        self.assertEqual((400, "unknown_category"), (status, body["error"]["code"]))
        download.assert_not_called()

    def test_downloader_unavailable_is_reported(self):
        self.state.values["device"] = False
        (status, _, body), download = self.grab()
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )
        download.assert_not_called()

        # The queue stays readable from the last known JDownloader state, so
        # Sonarr and Radarr do not count the outage against Quasarr.
        self.records = [jd_record("downloader")]
        with mock.patch(
            "quasarr.api.native.downloads.collect_packages",
            side_effect=lambda _state, **_kwargs: {
                "packages": list(self.records),
                "unread": ["jdownloader"],
            },
        ):
            status, _, body = call(self.app, "GET", "/api/v1/downloads")
        self.assertEqual(200, status)
        self.assertEqual(1, body["total"])
        self.assertFalse(body["downloader_connected"])

    def test_list_filters_and_conditional_requests(self):
        self.records = [
            protected_record(),
            jd_record("downloader", package_id=OTHER_ID, location="history"),
        ]
        status, headers, body = call(self.app, "GET", "/api/v1/downloads")
        self.assertEqual(200, status)
        self.assertEqual(2, body["total"])
        etag = headers["etag"]
        status, _, _ = call(
            self.app, "GET", "/api/v1/downloads", headers={"If-None-Match": etag}
        )
        self.assertEqual(304, status)

        status, _, body = call(self.app, "GET", "/api/v1/downloads", "state=completed")
        self.assertEqual([OTHER_ID], [item["id"] for item in body["items"]])
        status, _, body = call(
            self.app,
            "GET",
            "/api/v1/downloads",
            f"ids={PACKAGE_ID},Quasarr_tv_{'c' * 32}",
        )
        self.assertEqual([PACKAGE_ID], [item["id"] for item in body["items"]])
        self.assertEqual([f"Quasarr_tv_{'c' * 32}"], body["missing_ids"])
        status, _, body = call(self.app, "GET", "/api/v1/downloads", "state=bogus")
        self.assertEqual(400, status)

    def test_conditional_requests_accept_weak_and_listed_tags(self):
        self.records = [protected_record()]
        _, headers, _ = call(self.app, "GET", "/api/v1/downloads")
        etag = headers["etag"]
        for value in (f'"other", W/{etag}', "*"):
            status, headers, _ = call(
                self.app, "GET", "/api/v1/downloads", headers={"If-None-Match": value}
            )
            self.assertEqual(304, status, value)
            self.assertEqual("no-store", headers["cache-control"])
            self.assertEqual("1.0.0", headers["x-ddl-api-version"])

    def test_paging_values_out_of_range_are_clamped(self):
        _, _, body = call(self.app, "GET", "/api/v1/downloads", "limit=0&offset=-3")
        self.assertEqual((1, 0), (body["limit"], body["offset"]))
        _, _, body = call(self.app, "GET", "/api/v1/downloads", "limit=99999")
        self.assertEqual(1000, body["limit"])
        status, _, _ = call(self.app, "GET", "/api/v1/downloads", "limit=x")
        self.assertEqual(400, status)

    def test_origins_of_vanished_downloads_are_pruned(self):
        from quasarr.api.native import downloads

        db = self.state.get_db("native_downloads")
        db.update_store(PACKAGE_ID, json.dumps({"created_at": "2000-01-01T00:00:00Z"}))
        db.update_store(OTHER_ID, json.dumps({"created_at": downloads._now_iso()}))
        with mock.patch.dict(downloads._last_prune, {"at": -1e9}):
            call(self.app, "GET", "/api/v1/downloads")
        self.assertIsNone(db.retrieve(PACKAGE_ID))
        self.assertIsNotNone(db.retrieve(OTHER_ID))

    def test_snapshot_is_shared_between_close_requests(self):
        call(self.app, "GET", "/api/v1/downloads")
        call(self.app, "GET", "/api/v1/downloads")
        self.assertEqual(1, self.collect.call_count)

    def test_get_single_download(self):
        self.records = [protected_record()]
        status, _, body = call(self.app, "GET", f"/api/v1/downloads/{PACKAGE_ID}")
        self.assertEqual(200, status)
        self.assertEqual(PACKAGE_ID, body["download"]["id"])
        status, _, body = call(self.app, "GET", f"/api/v1/downloads/{OTHER_ID}")
        self.assertEqual((404, "download_not_found"), (status, body["error"]["code"]))
        status, _, _ = call(self.app, "GET", "/api/v1/downloads/not-an-id")
        self.assertEqual(404, status)

    def removes(self, *outcomes):
        """delete_package that drops the records of what it removed."""
        outcomes = iter(outcomes)

        def delete(_state, package_id, **_kwargs):
            removed = next(outcomes)
            if removed:
                self.records = [
                    record
                    for record in self.records
                    if package_id
                    not in (record.get("package_id"), record.get("comment"))
                ]
            return removed

        return mock.patch("quasarr.api.native.delete_package", side_effect=delete)

    def test_remove_single_and_batch(self):
        self.state.get_db("native_downloads").update_store(PACKAGE_ID, "{}")
        self.records = [protected_record()]
        with self.removes(True, False) as delete:
            status, _, _ = call(self.app, "DELETE", f"/api/v1/downloads/{PACKAGE_ID}")
            self.assertEqual(204, status)
            status, _, body = call(self.app, "DELETE", f"/api/v1/downloads/{OTHER_ID}")
            self.assertEqual(
                (404, "download_not_found"), (status, body["error"]["code"])
            )
        self.assertIsNone(self.state.get_db("native_downloads").retrieve(PACKAGE_ID))
        self.assertEqual(PACKAGE_ID, delete.call_args_list[0].args[1])
        self.assertTrue(delete.call_args_list[0].kwargs["delete_files"])
        self.records = [protected_record(), protected_record(OTHER_ID)]
        with self.removes(True) as keep:
            status, _, _ = call(
                self.app,
                "DELETE",
                f"/api/v1/downloads/{OTHER_ID}",
                "delete_data=false",
            )
        self.assertEqual(204, status)
        self.assertFalse(keep.call_args.kwargs["delete_files"])
        status, _, body = call(
            self.app, "DELETE", f"/api/v1/downloads/{OTHER_ID}", "delete_data=maybe"
        )
        self.assertEqual((400, "invalid_parameter"), (status, body["error"]["code"]))
        self.records = [protected_record(), protected_record(OTHER_ID)]
        with self.removes(True, False):
            status, _, body = call(
                self.app,
                "DELETE",
                "/api/v1/downloads",
                f"ids={PACKAGE_ID},{OTHER_ID},bogus",
            )
        self.assertEqual(207, status)
        self.assertEqual(
            [True, False, False], [result["removed"] for result in body["results"]]
        )
        status, _, body = call(self.app, "DELETE", "/api/v1/downloads")
        self.assertEqual(400, status)

    def test_partly_removed_download_is_not_reported_as_removed(self):
        self.state.get_db("native_downloads").update_store(PACKAGE_ID, "{}")
        self.records = [jd_record("linkgrabber")]
        with mock.patch("quasarr.api.native.delete_package", return_value=True):
            status, _, body = call(
                self.app, "DELETE", "/api/v1/downloads", f"ids={PACKAGE_ID}"
            )
        self.assertEqual(207, status)
        self.assertEqual("removal_failed", body["results"][0]["error"]["code"])
        self.assertIsNotNone(self.state.get_db("native_downloads").retrieve(PACKAGE_ID))

    def test_failed_removal_is_not_reported_as_missing(self):
        self.records = [protected_record()]
        with mock.patch("quasarr.api.native.delete_package", return_value=False):
            status, _, body = call(
                self.app, "DELETE", f"/api/v1/downloads/{PACKAGE_ID}"
            )
        self.assertEqual((503, "removal_failed"), (status, body["error"]["code"]))

    def test_removal_while_jdownloader_is_offline_does_not_wait_for_it(self):
        with (
            mock.patch("quasarr.api.native.delete_package") as delete,
            mock.patch(
                "quasarr.api.native.native_downloads.downloads_snapshot",
                return_value=([], ("jdownloader",)),
            ),
        ):
            status, _, body = call(
                self.app, "DELETE", f"/api/v1/downloads/{PACKAGE_ID}"
            )
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )
        delete.assert_not_called()

    def test_failed_removal_while_jdownloader_drops_out_is_not_reported_as_missing(
        self,
    ):
        with (
            mock.patch("quasarr.api.native.delete_package", return_value=False),
            mock.patch(
                "quasarr.api.native.native_downloads.downloads_snapshot",
                side_effect=[([{"id": PACKAGE_ID}], ()), ([], ("jdownloader",))],
            ),
        ):
            status, _, body = call(
                self.app, "DELETE", f"/api/v1/downloads/{PACKAGE_ID}"
            )
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )

    def test_lost_jdownloader_during_a_change_answers_at_once(self):
        self.records = [protected_record()]

        def reconnect(*args, **kwargs):
            raise native_api.MYJDException("JDownloader is not connected")

        with mock.patch("quasarr.api.native.delete_package", side_effect=reconnect):
            status, _, body = call(
                self.app, "DELETE", f"/api/v1/downloads/{PACKAGE_ID}"
            )
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )

    def test_retry_while_jdownloader_is_offline_does_not_wait_for_it(self):
        with (
            mock.patch("quasarr.api.native.delete_package") as delete,
            mock.patch(
                "quasarr.api.native.native_downloads.downloads_snapshot",
                return_value=([], ("jdownloader",)),
            ),
        ):
            status, _, body = call(
                self.app, "POST", f"/api/v1/downloads/{PACKAGE_ID}/retry"
            )
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )
        delete.assert_not_called()

    def test_repeated_grab_while_jdownloader_collects_is_not_resubmitted(self):
        (status, _, first), download = self.grab()
        self.assertEqual(201, status)
        self.records = []
        (status, _, again), download = self.grab()
        self.assertEqual(200, status)
        self.assertFalse(again["created"])
        self.assertEqual(first["download"]["id"], again["download"]["id"])
        download.assert_not_called()

    def test_grab_stays_visible_while_jdownloader_collects(self):
        (status, headers, first), _ = self.grab()
        self.assertEqual(201, status)
        package_id = first["download"]["id"]
        status, _, body = call(self.app, "GET", headers["location"])
        self.assertEqual((200, "queued"), (status, body["download"]["state"]))
        status, _, body = call(
            self.app, "GET", "/api/v1/downloads", f"ids={package_id}"
        )
        self.assertEqual([package_id], [item["id"] for item in body["items"]])
        self.assertEqual([], body["missing_ids"])
        with mock.patch(
            "quasarr.api.native.delete_package", return_value=False
        ) as delete:
            status, _, body = call(self.app, "DELETE", headers["location"])
        self.assertEqual((503, "removal_failed"), (status, body["error"]["code"]))
        delete.assert_called_once()

    def test_package_found_in_jdownloader_is_no_longer_pending(self):
        (_, _, first), _ = self.grab()
        package_id = first["download"]["id"]
        self.records = [jd_record("downloader", package_id=package_id)]
        call(self.app, "GET", "/api/v1/downloads")
        self.assertNotIn(package_id, native_downloads._pending)
        self.records = []
        native_downloads.invalidate_snapshot()
        status, _, body = call(self.app, "GET", f"/api/v1/downloads/{package_id}")
        self.assertEqual((404, "download_not_found"), (status, body["error"]["code"]))

    def test_solved_captcha_is_not_grabbed_again_before_jdownloader_shows_it(self):
        (_, _, first), _ = self.grab()
        package_id = first["download"]["id"]
        self.records = [protected_record(package_id)]
        (status, _, body), download = self.grab()
        self.assertEqual("awaiting_interaction", body["download"]["state"])
        download.assert_not_called()
        self.records = []
        (status, _, body), download = self.grab()
        self.assertEqual((200, "queued"), (status, body["download"]["state"]))
        download.assert_not_called()

    def test_a_read_from_before_the_grab_does_not_settle_it(self):
        read_at = native_downloads.time.monotonic()
        native_downloads.mark_pending(PACKAGE_ID)
        self.assertEqual(
            {PACKAGE_ID},
            native_downloads._settle_pending(set(), {PACKAGE_ID}, read_at - 1),
        )
        self.assertEqual(
            set(),
            native_downloads._settle_pending(
                set(), {PACKAGE_ID}, native_downloads.time.monotonic()
            ),
        )

    def test_a_captcha_keeps_its_grab_pending_after_a_polling_gap(self):
        native_downloads.mark_pending(PACKAGE_ID)
        later = native_downloads.time.monotonic() + (
            native_downloads.PENDING_GRAB_SECONDS + 1
        )
        with mock.patch.object(native_downloads.time, "monotonic", return_value=later):
            self.assertEqual(
                {PACKAGE_ID},
                native_downloads._settle_pending({PACKAGE_ID}, set(), later),
            )

    def test_an_outage_does_not_record_a_failed_release(self):
        state = mock.MagicMock()
        with shared_state_module.reconnect_without_waiting():
            jd_connection._reconnect.lost = True
            result = native_api_downloads_module.fail("Synthetic", PACKAGE_ID, state)
        self.assertTrue(result["failed"])
        state.get_db.assert_not_called()

    def test_retry_keeps_the_identity_of_the_original_grab(self):
        (_, _, body), _ = self.grab()
        package_id = body["download"]["id"]
        self.records = [
            jd_record(
                "downloader",
                package_id=package_id,
                location="history",
                error="Archive broken",
            )
        ]
        with (
            self.removes(True),
            mock.patch(
                "quasarr.api.native.download",
                side_effect=lambda *a, **kw: {"package_id": kw["checked_package_id"]},
            ) as download,
        ):
            status, _, body = call(
                self.app,
                "POST",
                f"/api/v1/downloads/{package_id}/retry",
                headers={"User-Agent": "Radarr/5.0.0.0"},
            )
        self.assertEqual(202, status)
        self.assertEqual(package_id, body["download"]["id"])
        self.assertEqual("Sonarr/4.0.0.0", download.call_args.args[1])

    def test_failed_retry_stays_retryable_when_its_origin_was_pruned(self):
        (_, _, body), _ = self.grab()
        package_id = body["download"]["id"]
        self.records = [
            jd_record(
                "downloader",
                package_id=package_id,
                location="history",
                error="Archive broken",
            )
        ]

        def pruned(*_args, **_kwargs):
            native_downloads.delete_origin(package_id)
            raise native_api.ApiError(503, "downloader_unavailable", "synthetic")

        with (
            self.removes(True),
            mock.patch("quasarr.api.native._run_grab", side_effect=pruned),
        ):
            status, _, _ = call(
                self.app, "POST", f"/api/v1/downloads/{package_id}/retry"
            )
        self.assertEqual(503, status)
        self.assertIsNotNone(self.state.get_db("failed").retrieve(package_id))
        origin = native_downloads.get_origin(package_id)
        self.assertEqual(self.release_id, origin["release_id"])
        self.assertEqual("Sonarr/4.0.0.0", origin["client"])

    def test_removed_captcha_does_not_come_back_as_pending(self):
        (_, _, body), _ = self.grab()
        package_id = body["download"]["id"]
        self.records = [protected_record(package_id)]
        with self.removes(True):
            status, _, _ = call(self.app, "DELETE", f"/api/v1/downloads/{package_id}")
        self.assertEqual(204, status)
        status, _, _ = call(self.app, "GET", f"/api/v1/downloads/{package_id}")
        self.assertEqual(404, status)

    def test_package_in_jdownloader_outweighs_a_recorded_failure(self):
        self.records = [
            {
                "type": "failed",
                "comment": PACKAGE_ID,
                "details": {"name": "x"},
                "error": "Retry failed",
            },
            jd_record("downloader"),
        ]
        failed = self.state.get_db("failed")
        failed.update_store(PACKAGE_ID, json.dumps(json.dumps({"error": "x"})))
        native_downloads.invalidate_snapshot()
        items, _ = native_downloads.downloads_snapshot(max_age=0)
        self.assertEqual(["downloading"], [item["state"] for item in items])
        # Not restored by a retry, so not Quasarr's to drop
        self.assertIsNotNone(failed.retrieve(PACKAGE_ID))
        native_downloads.restore_failure(PACKAGE_ID, None, "Synthetic", "x")
        native_downloads.invalidate_snapshot()
        native_downloads.downloads_snapshot(max_age=0)
        self.assertIsNone(failed.retrieve(PACKAGE_ID))

    def test_grab_of_a_package_without_origin_records_it(self):
        (_, _, body), _ = self.grab()
        package_id = body["download"]["id"]
        native_downloads.delete_origin(package_id)
        self.records = [jd_record("downloader", package_id=package_id)]
        (status, _, body), download = self.grab()
        self.assertEqual(200, status)
        self.assertEqual(self.release_id, body["download"]["release_id"])
        download.assert_not_called()

    def test_pending_grabs_expire(self):
        (_, _, first), _ = self.grab()
        package_id = first["download"]["id"]
        later = native_downloads.time.monotonic() + (
            native_downloads.PENDING_GRAB_SECONDS + 1
        )
        with mock.patch.object(native_downloads.time, "monotonic", return_value=later):
            native_downloads.invalidate_snapshot()
            status, _, _ = call(self.app, "GET", f"/api/v1/downloads/{package_id}")
        self.assertEqual(404, status)
        self.assertEqual({}, native_downloads._pending)

    def test_grab_needs_a_connected_snapshot_to_rule_out_a_duplicate(self):
        with mock.patch(
            "quasarr.api.native.native_downloads.downloads_snapshot",
            return_value=([], ("jdownloader",)),
        ):
            (status, _, body), download = self.grab()
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )
        download.assert_not_called()

    def test_grab_during_a_jdownloader_outage_is_not_a_failed_release(self):
        self.state.get_db("failed").update_store("placeholder", "{}")

        def lost(*args, **kwargs):
            jd_connection._reconnect.lost = True
            package_id = kwargs["checked_package_id"]
            self.state.get_db("failed").update_store(package_id, "{}")
            return {"package_id": package_id, "failed": True, "success": False}

        with mock.patch("quasarr.api.native.download", side_effect=lost):
            status, _, body = call(
                self.app,
                "POST",
                "/api/v1/downloads",
                headers={"User-Agent": "Sonarr/4.0.0.0"},
                body={"release_id": self.release_id},
            )
        self.assertEqual(
            (503, "downloader_unavailable"), (status, body["error"]["code"])
        )
        self.assertEqual(["placeholder"], list(self.state.get_db("failed").rows))

    def test_retry_is_not_acknowledged_when_the_failed_download_stays(self):
        (status, _, body), _ = self.grab()
        package_id = body["download"]["id"]
        self.records = [
            jd_record(
                "downloader",
                package_id=package_id,
                location="history",
                error="Archive broken",
            )
        ]
        with mock.patch("quasarr.api.native.delete_package", return_value=False):
            (status, _, body), download = self._retry(package_id)
        self.assertEqual((503, "removal_failed"), (status, body["error"]["code"]))
        download.assert_not_called()

    def test_retry_failed_native_download(self):
        (status, _, body), _ = self.grab()
        package_id = body["download"]["id"]
        self.records = [
            jd_record(
                "downloader",
                package_id=package_id,
                location="history",
                error="Archive broken",
            )
        ]

        def delete_package(*args, **kwargs):
            self.records = []
            return True

        with mock.patch(
            "quasarr.api.native.delete_package", side_effect=delete_package
        ) as delete:
            (status, _, body), download = self._retry(package_id)
        self.assertEqual(202, status)
        delete.assert_called_once()
        download.assert_called_once()
        self.assertEqual(package_id, body["download"]["id"])

    def test_failed_retry_keeps_the_download_failed_and_retryable(self):
        (status, _, body), _ = self.grab()
        package_id = body["download"]["id"]
        self.records = [
            jd_record(
                "downloader",
                package_id=package_id,
                location="history",
                error="Archive broken",
            )
        ]

        def delete_package(*args, **kwargs):
            self.records = []
            return True

        with (
            mock.patch("quasarr.api.native.delete_package", side_effect=delete_package),
            mock.patch("quasarr.api.native.download", return_value={}),
        ):
            status, _, body = call(
                self.app, "POST", f"/api/v1/downloads/{package_id}/retry", body={}
            )
        self.assertEqual((502, "download_not_started"), (status, body["error"]["code"]))
        stored = json.loads(
            json.loads(self.state.get_db("failed").retrieve(package_id))
        )
        self.assertEqual("Archive broken", stored["error"])
        self.records = [
            {
                "type": "failed",
                "comment": package_id,
                "details": {"name": stored["title"]},
                "error": stored["error"],
            }
        ]
        _, _, body = call(self.app, "GET", f"/api/v1/downloads/{package_id}")
        self.assertTrue(body["download"]["retryable"])

    def test_retry_is_refused_unless_failed_with_known_release(self):
        (status, _, body), _ = self.grab()
        package_id = body["download"]["id"]
        self.records = [jd_record("downloader", package_id=package_id)]
        (status, _, body), download = self._retry(package_id)
        self.assertEqual((409, "not_retryable"), (status, body["error"]["code"]))
        download.assert_not_called()

        self.records = [
            jd_record("downloader", package_id=OTHER_ID, location="history", error="x")
        ]
        (status, _, body), download = self._retry(OTHER_ID)
        self.assertEqual((409, "not_retryable"), (status, body["error"]["code"]))

    def _retry(self, package_id):
        from quasarr.api.native import downloads

        downloads.invalidate_snapshot()
        with (
            mock.patch(
                "quasarr.api.native.download",
                side_effect=lambda *a, **k: {
                    "package_id": k["checked_package_id"],
                    "success": True,
                    "title": "t",
                },
            ) as download,
        ):
            response = call(
                self.app, "POST", f"/api/v1/downloads/{package_id}/retry", body={}
            )
        return response, download


class LegacyCompatibilityTests(unittest.TestCase):
    def test_newznab_titles_keep_the_source_prefix(self):
        from quasarr.api.arr import setup_arr_routes

        app = Bottle()
        setup_arr_routes(app)
        release = search_release()
        with (
            mock.patch("quasarr.api.arr.get_search_results", return_value=[release]),
            mock.patch(
                "quasarr.api.arr.determine_search_categories", return_value=[5000]
            ),
        ):
            environ = {}
            setup_testing_defaults(environ)
            environ.update(
                {
                    "PATH_INFO": "/api",
                    "QUERY_STRING": "t=tvsearch&imdbid=tt0000001&season=1&ep=1&cat=5000",
                    "HTTP_USER_AGENT": "Sonarr/4.0.0.0",
                }
            )
            body = b"".join(app(environ, lambda *a: None)).decode()
        self.assertIn(
            "<title>&#127367;&#127367; &#8205;Synthetic.Show.S01E01.German.1080p.WEB.x264-GRP</title>",
            body,
        )

    def test_sabnzbd_queue_keeps_status_prefixes(self):
        from quasarr.downloads.packages import get_packages

        with (
            mock.patch(
                "quasarr.downloads.packages.get_download_category_from_package_id",
                return_value="tv",
            ),
            mock.patch(
                "quasarr.downloads.packages._local_records",
                return_value=[protected_record()],
            ),
            mock.patch(
                "quasarr.downloads.backends.active_backend", return_value=(None, None)
            ),
        ):
            queue = get_packages(FakeSharedState())["queue"]
        self.assertEqual(
            "🔒 \u200dSynthetic.Show.S01E01.1080p.WEB-GRP",
            queue[0]["filename"],
        )


if __name__ == "__main__":
    unittest.main()
