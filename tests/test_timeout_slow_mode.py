# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import unittest

from quasarr import constants
from quasarr.constants import (
    BROWSER_SOLVER_REQUEST_TIMEOUT_SECONDS,
    TIMEOUT_SLOW_MODE_DEFINITIONS,
    apply_timeout_slow_mode_settings,
)
from quasarr.search.sources.templates.rm import download as rm_downloads


class TimeoutSlowModeTests(unittest.TestCase):
    def tearDown(self):
        apply_timeout_slow_mode_settings({"browser_solver": False})

    def test_browser_solver_timeout_definition_defaults(self):
        self.assertIn("browser_solver", TIMEOUT_SLOW_MODE_DEFINITIONS)
        definition = TIMEOUT_SLOW_MODE_DEFINITIONS["browser_solver"]
        self.assertEqual(definition["base_seconds"], 90)
        self.assertEqual(definition["slow_seconds"], 180)
        self.assertEqual(BROWSER_SOLVER_REQUEST_TIMEOUT_SECONDS, 90)

    def test_apply_timeout_slow_mode_toggles_browser_solver_value(self):
        # Enable slow mode
        resolved = apply_timeout_slow_mode_settings({"browser_solver": True})
        self.assertEqual(resolved["BROWSER_SOLVER_REQUEST_TIMEOUT_SECONDS"], 180)
        self.assertEqual(constants.BROWSER_SOLVER_REQUEST_TIMEOUT_SECONDS, 180)
        self.assertEqual(rm_downloads.BROWSER_SOLVER_REQUEST_TIMEOUT_SECONDS, 180)

        # Disable slow mode
        resolved = apply_timeout_slow_mode_settings({"browser_solver": False})
        self.assertEqual(resolved["BROWSER_SOLVER_REQUEST_TIMEOUT_SECONDS"], 90)
        self.assertEqual(constants.BROWSER_SOLVER_REQUEST_TIMEOUT_SECONDS, 90)
        self.assertEqual(rm_downloads.BROWSER_SOLVER_REQUEST_TIMEOUT_SECONDS, 90)
