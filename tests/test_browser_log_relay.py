"""Relayed browser logs name the running browser and keep its version."""

import importlib.util
import io
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

SUPERVISOR = Path(__file__).resolve().parents[1] / "docker" / "supervisor.py"


def load_supervisor():
    stub = types.ModuleType("quasarr_local_ipc")
    stub.request = lambda *args, **kwargs: None
    with patch.dict(sys.modules, {"quasarr_local_ipc": stub}):
        spec = importlib.util.spec_from_file_location("quasarr_supervisor", SUPERVISOR)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class BrowserLogRelayTests(unittest.TestCase):
    def relay(self, text, default_level="INFO"):
        supervisor = load_supervisor()
        lines = []

        class Recorder:
            def __getattr__(self, level):
                return lambda template, *args: lines.append(
                    (level, template.format(*args))
                )

        with patch.object(supervisor, "get_logger", return_value=Recorder()):
            supervisor.relay_browser_logs(io.StringIO(text), default_level)
        return lines

    def test_ready_line_reports_running_browser_and_version(self):
        lines = self.relay(
            "2026-12-18T14:18:54 INFO  Browser ready: Chromium 156 on 8191\n"
        )
        self.assertEqual([("info", "Browser Running: Chromium 156")], lines)

    def test_ready_line_does_not_expose_the_socket_path(self):
        lines = self.relay(
            "2026-12-18T14:18:54 INFO  Browser ready: Chromium 156 on /run/quasarr.invalid/browser.sock\n"
        )
        self.assertEqual([("info", "Browser Running: Chromium 156")], lines)

    def test_other_browser_log_lines_pass_through(self):
        lines = self.relay("2026-12-18T14:18:55 INFO  Waiting for request\n")
        self.assertEqual([("info", "Waiting for request")], lines)

    def test_runtime_startup_line_passes_through_unchanged(self):
        lines = self.relay("2026-12-18T14:18:55 INFO  Browser Running: Chromium 156\n")
        self.assertEqual([("info", "Browser Running: Chromium 156")], lines)


if __name__ == "__main__":
    unittest.main()
