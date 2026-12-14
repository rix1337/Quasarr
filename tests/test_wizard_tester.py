"""Contract checks for the live, read-only template walkthrough."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import wizard_tester


def response(**data):
    return SimpleNamespace(ok=True, json=lambda: {"success": True, **data})


class WizardTesterTests(unittest.TestCase):
    def setUp(self):
        self.page = Mock()
        self.sites = response(
            sites=[{"kind": "builtin", "key": "AB", "hostname": "ab.invalid"}]
        )
        self.template = response(
            shipped={"feeds": [{"category": 2000}], "search": {"categories": [2000]}},
            code_steps=[],
        )

    def check(self, *keys):
        with patch("builtins.print"):
            return wizard_tester.check_sites(
                self.page, "https://ui.invalid", keys, {}, []
            )

    def test_incomplete_or_empty_walkthrough_cannot_pass(self):
        for replies in [
            [SimpleNamespace(ok=False, status=401)],
            [response(sites=[])],
            [self.sites, SimpleNamespace(ok=False, status=404)],
            [self.sites, response(shipped={"feeds": []}, code_steps=["feed"])],
        ]:
            self.page.request.get.side_effect = replies
            self.assertFalse(self.check())

    @patch("wizard_tester.run_wizard")
    def test_requires_verified_search_and_all_requested_sites(self, walk):
        for verified, keys, expected in [
            (set(), [], False),
            ({2000}, ["AB", "CD"], False),
            ({2000}, ["AB"], True),
        ]:
            self.page.request.get.side_effect = [self.sites, self.template]
            walk.return_value = verified, self.template.json()["shipped"]
            self.assertEqual(self.check(*keys), expected)
