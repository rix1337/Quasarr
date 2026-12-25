import unittest
from unittest.mock import MagicMock, patch

from quasarr.providers import version


def _response(status_code, *, json_data=None, headers=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.text = text
    if json_data is not None:
        resp.json.return_value = json_data
    return resp


class LatestVersionCheckTests(unittest.TestCase):
    def setUp(self):
        self._prev_etag = version._latest_etag
        self._prev_tag = version._latest_tag
        version._latest_etag = None
        version._latest_tag = None

    def tearDown(self):
        version._latest_etag = self._prev_etag
        version._latest_tag = self._prev_tag

    def test_caches_etag_and_reuses_tag_on_304(self):
        calls = []

        def fake_get(url, headers=None, timeout=None, **kwargs):
            calls.append((url, dict(headers or {}), kwargs))
            if len(calls) == 1:
                return _response(
                    200,
                    json_data={"tag_name": "v.9.2.0"},
                    headers={"ETag": 'W/"abc123"'},
                )
            return _response(304)

        with patch("requests.get", side_effect=fake_get):
            first = version.get_latest_version()
            second = version.get_latest_version()

        self.assertEqual("v.9.2.0", first)
        self.assertEqual("v.9.2.0", second)
        self.assertNotIn("If-None-Match", calls[0][1])
        self.assertEqual('W/"abc123"', calls[1][1].get("If-None-Match"))

    def test_falls_back_to_release_redirect_on_403_rate_limit(self):
        calls = []

        def fake_get(url, headers=None, timeout=None, **kwargs):
            calls.append((url, kwargs))
            if len(calls) == 1:
                return _response(403, text='{"message":"API rate limit exceeded"}')
            return _response(
                302,
                headers={
                    "Location": "https://github.com/rix1337/Quasarr/releases/tag/v.9.2.1"
                },
            )

        with patch("requests.get", side_effect=fake_get):
            tag = version.get_latest_version()

        self.assertEqual("v.9.2.1", tag)
        self.assertEqual(2, len(calls))
        self.assertFalse(calls[1][1].get("allow_redirects"))

    def test_falls_back_to_release_redirect_on_429(self):
        responses = [
            _response(429, text="Too Many Requests"),
            _response(
                302,
                headers={
                    "Location": "https://github.com/rix1337/Quasarr/releases/tag/v.9.2.2?from=latest"
                },
            ),
        ]

        with patch("requests.get", side_effect=responses):
            tag = version.get_latest_version()

        self.assertEqual("v.9.2.2", tag)

    def test_raises_original_api_error_when_redirect_fallback_fails(self):
        responses = [
            _response(403, text="rate limit"),
            _response(200, headers={}),
        ]

        with patch("requests.get", side_effect=responses):
            with self.assertRaises(RuntimeError) as ctx:
                version.get_latest_version()

        self.assertIn("GitHub API error: 403 rate limit", str(ctx.exception))

    def test_does_not_use_redirect_fallback_on_non_rate_limit_error(self):
        with patch(
            "requests.get", return_value=_response(500, text="boom")
        ) as mock_get:
            with self.assertRaises(RuntimeError) as ctx:
                version.get_latest_version()

        self.assertIn("GitHub API error: 500 boom", str(ctx.exception))
        self.assertEqual(1, mock_get.call_count)

    def test_is_newer_handles_v_dot_tags(self):
        self.assertTrue(version.is_newer("v.9.2.0", "9.1.9"))
        self.assertFalse(version.is_newer("v.9.1.9", "9.1.9"))


if __name__ == "__main__":
    unittest.main()
