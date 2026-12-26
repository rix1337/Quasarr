"""Every downloader text the browser shows has an entry in each language."""

import ast
import json
import re
import unittest
from pathlib import Path
from string import Formatter
from unittest.mock import patch

from quasarr.downloads.packages.presentation import (
    _PHASE_EMOJI,
    history_slot,
    queue_slot,
    source_emoji,
)
from quasarr.downloads.packages.unextracted import UNEXTRACTED_ERROR
from quasarr.i18n import LANGUAGES, LogMessage
from quasarr.web.packages import render_packages

PACKAGE = Path(__file__).resolve().parents[1] / "quasarr"
BACKENDS = PACKAGE / "downloads" / "backends"
# JDownloader states and reasons that are assembled from its own status fields.
JD_TEXTS = {
    "Downloading",
    "Extracting",
    "Linkgrabber",
    "Paused",
    "File error in package",
    UNEXTRACTED_ERROR,
    "Links offline for all mirrors",
    "Links not downloadable for all mirrors",
}


def constants(node):
    """Plain texts of an expression, including both sides of a condition."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return constants(node.body) | constants(node.orelse)
    return set()


def browser_texts():
    texts = set(JD_TEXTS)
    for path in BACKENDS.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                if getattr(node.func, "id", "") == "LogMessage":
                    texts |= constants(node.args[0])
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if getattr(key, "value", None) == "reason":
                        texts |= constants(value)
            elif isinstance(node, ast.Assign):
                if getattr(node.targets[0], "id", "") == "reason":
                    texts |= constants(node.value)
    for name in ("downloader", "jdownloader"):
        path = PACKAGE / "storage" / "setup" / f"{name}.py"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in {
                "_failure",
                "render_fail",
                "render_reconnect_success",
            }:
                texts |= constants(node.args[0])
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if getattr(key, "value", None) == "message":
                        texts |= constants(value)
    return {text for text in texts if text}


class DownloaderCatalogTests(unittest.TestCase):
    def test_every_status_emoji_belongs_to_a_label_in_use(self):
        labels = browser_texts() | {"CAPTCHA not solved!"}
        self.assertEqual(set(), set(_PHASE_EMOJI) - labels)

    def test_queue_titles_start_with_the_status_emoji(self):
        for phase, emoji in {**_PHASE_EMOJI, "Something new": "⏳"}.items():
            slot = queue_slot(
                package_id="1", title="The.Sample-GRP", phase=phase, category="tv"
            )
            self.assertEqual(f"{emoji} \u200dThe.Sample-GRP", slot["filename"])
            self.assertEqual("The.Sample-GRP", slot["name"])

    def test_source_keys_become_letter_emoji(self):
        self.assertEqual("🅰\ufe0e🆉", source_emoji("az"))
        self.assertEqual("🅱\ufe0e🅾\ufe0e🅿\ufe0e", source_emoji("bop"))
        self.assertEqual("🅲❶", source_emoji("c1"))

    def test_browser_texts_are_in_each_language(self):
        texts = browser_texts()
        self.assertIn("Checking links", texts)
        self.assertIn("Could not check the Haul connection", texts)
        for text in texts:
            self.assertFalse([f for _, f, *_ in Formatter().parse(text) if f], text)
        for language in LANGUAGES:
            path = PACKAGE / "web" / "static" / "i18n" / f"{language}.json"
            catalog = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual({t for t in texts if not catalog.get(t)}, set(), language)

    def test_package_page_and_captcha_results_are_in_each_language(self):
        rows = [
            history_slot(
                package_id="Quasarr_tv_1",
                title="",
                category=category,
                size=1,
                storage="/",
                archive=True,
                extraction=extraction,
            )
            for category in ("tv", "not_quasarr")
            for extraction in ("", "RUNNING", "SUCCESSFUL", "FAILED")
        ]
        queue = [
            queue_slot(
                package_id="Quasarr_tv_1",
                title="",
                phase="Paused",
                category=category,
                archive=True,
            )
            for category in ("tv", "not_quasarr")
        ]
        texts = set()
        with patch(
            "quasarr.web.packages.render_centered_html", side_effect=lambda html: html
        ):
            for deleted in ("0", "1"):
                page = render_packages({"queue": queue, "history": rows}, deleted)
                for status in re.findall('<div class="status-message[^>]*>', page):
                    self.assertIn("data-ui", status)
                texts |= set(
                    re.findall(r">\s*([^<>{}]*[A-Za-z]{3}[^<>{}]*?)\s*<", page)
                )
                texts |= set(re.findall(r'(?:title|aria-label)="([^"]+)"', page))
        # The script names the count; a category name is the user's own text.
        texts = {t for t in texts if not t.startswith("Show ")} - {"tv"}
        self.assertLessEqual({"Extracted", "Not a Quasarr package"}, texts)
        captcha = PACKAGE / "api" / "captcha" / "__init__.py"
        for node in ast.walk(ast.parse(captcha.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "attr", "") == "result"
                and node.args
            ):
                texts |= constants(node.args[0])
        self.assertIn("No valid links found.", texts)
        for language in LANGUAGES:
            path = PACKAGE / "web" / "static" / "i18n" / f"{language}.json"
            catalog = json.loads(path.read_text(encoding="utf-8"))
            missing = {t for t in texts if t.lstrip("✓ ") not in catalog}
            self.assertEqual(missing, set(), language)

    def test_delete_prompts_are_in_each_language(self):
        script = PACKAGE / "web" / "static" / "packages.js"
        texts = set(
            re.findall(
                r"'((?:Remove this package|This will permanently|Delete Package)[^']*)'",
                script.read_text(encoding="utf-8"),
            )
        )
        self.assertEqual(len(texts), 7)
        page = (PACKAGE / "web" / "actions.py").read_text(encoding="utf-8")
        for text in texts:
            self.assertIn(f'"{text.replace("&", "&amp;")}"', page)
        for language in LANGUAGES:
            path = PACKAGE / "web" / "static" / "i18n" / f"{language}.json"
            catalog = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual({t for t in texts if not catalog.get(t)}, set(), language)

    def test_backends_never_send_log_language_to_the_browser(self):
        logs = {"crit", "debug", "error", "info", "trace", "warn"}
        for name in (
            "haul.py",
            "haul_http.py",
            "pyload.py",
            "pyload_http.py",
            "job_rows.py",
            "job_store.py",
            "lifecycle.py",
            "__init__.py",
        ):
            tree = ast.parse((BACKENDS / name).read_text(encoding="utf-8"))
            calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
            in_logs = {
                id(arg)
                for call in calls
                if getattr(call.func, "id", "") in logs
                for arg in call.args
            }
            for call in calls:
                if getattr(call.func, "id", "") == "translate":
                    self.assertIn(id(call), in_logs, f"{name}:{call.lineno}")
        self.assertEqual(str(LogMessage("Checking links")), "Checking links")


if __name__ == "__main__":
    unittest.main()
