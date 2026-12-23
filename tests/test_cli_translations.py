"""The existing pre-commit test suite checks the shipped CLI catalogs against Python."""

import ast
import io
import json
import os
import re
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
from string import Formatter
from unittest.mock import patch

import cli_tester
from quasarr import i18n
from quasarr.i18n import LANGUAGES
from quasarr.providers import log, shared_state
from quasarr.providers.hostname_issues import mark_hostname_issue

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "quasarr"
OUTPUT = {
    "print",
    "input",
    "trace",
    "debug",
    "info",
    "warn",
    "error",
    "crit",
    "log_func",
}
CLI_OUTPUT = {
    "HTML",
    "Panel",
    "MenuSelector",
    "PaginatedSelector",
    "TextInput",
    "LoadingScreen",
    "add_task",
    "add_column",
    "confirm",
    "password",
    "exit",
}
# These traces consist of field names and values, with no prose to translate.
DIAGNOSTICS = (
    "is_collecting = ",
    "archive_info[",
    "parse_download_item tab=",
    "notes_transformed tab=",
    "query='",
    "tab=",
    "chosen_title_source=",
    "Browser: GET ",
)


def fields(text):
    return Counter(
        (name, spec, conversion)
        for _, name, spec, conversion in Formatter().parse(text)
        if name is not None
    )


def markup(text):
    return re.findall(
        r"</?[a-z]+>|\[/?(?:bold |red|green|cyan|yellow|dim)[a-z ]*\]", text
    )


def literal_text(expr):
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.JoinedStr):
        return "".join(literal_text(part) for part in expr.values)
    if isinstance(expr, ast.BinOp):
        return literal_text(expr.left) + literal_text(expr.right)
    return ""


class CatalogTests(unittest.TestCase):
    def test_cli_and_log_translations(self):
        messages = set()
        for path in [ROOT / "cli_tester.py", *PACKAGE.rglob("*.py")]:
            if path.parent == PACKAGE / "i18n":
                continue
            targets = OUTPUT | CLI_OUTPUT if path.name == "cli_tester.py" else OUTPUT
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                name = getattr(node.func, "id", None) or getattr(
                    node.func, "attr", None
                )
                where = f"{path.relative_to(ROOT)}:{node.lineno}"
                arg = node.args[0]
                if isinstance(node.func, ast.Name) and name in {
                    "translate",
                    "LogMessage",
                }:
                    self.assertIsInstance(arg, ast.Constant, where)
                    self.assertIsInstance(arg.value, str, where)
                    messages.add(arg.value)
                    if node.keywords:
                        self.assertEqual(
                            {field[0] for field in fields(arg.value)},
                            {kw.arg for kw in node.keywords},
                            where,
                        )
                elif name in targets or name == "mark_hostname_issue":
                    text = literal_text(
                        node.args[-1] if name == "mark_hostname_issue" else arg
                    )
                    if name in {"trace", "debug"} and text.startswith(DIAGNOSTICS):
                        continue
                    if text in {"uv sync --group dev", '" S" => "'}:
                        continue
                    self.assertNotRegex(
                        re.sub(r"</?[a-z]+>", "", text),
                        r"[A-Za-z]{2,}",
                        f"{where}: wrap output in translate()",
                    )

        for lang in LANGUAGES:
            path = PACKAGE / "i18n" / f"{lang}.json"
            catalog = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(messages, set(catalog), path.name)
            for key, value in catalog.items():
                with self.subTest(language=lang, message=key):
                    self.assertIsInstance(value, str)
                    self.assertTrue(value.strip())
                    self.assertEqual(fields(key), fields(value))
                    self.assertEqual(markup(key), markup(value))


class LanguageTests(unittest.TestCase):
    def language(self, code, zone="Europe/Berlin"):
        self.enterContext(patch.dict(os.environ, QUASARR_LANGUAGE=code, TZ=zone))
        i18n._catalog.cache_clear()
        self.addCleanup(i18n._catalog.cache_clear)

    def test_override_and_timezone(self):
        for zone, expected in (
            (None, "en"),
            ("UTC", "en"),
            ("Europe/London", "en"),
            ("Australia/Adelaide", "en"),
            ("Australia/Sydney", "en"),
            ("America/Guyana", "en"),
            ("Pacific/Auckland", "en"),
            ("Europe/Busingen", "de"),
            ("Europe/Vaduz", "de"),
            (":/usr/share/zoneinfo/Europe/Berlin", "de"),
            ("right/America/Bogota", "es"),
            ("posix/America/Santiago", "es"),
            ("America/Argentina/Buenos_Aires", "es"),
            ("America/Coyhaique", "es"),
            ("America/La_Paz", "es"),
            ("America/Montevideo", "es"),
            ("Pacific/Galapagos", "es"),
            ("Unknown/Zone", "en"),
            ("Europe/Berlin", "de"),
            (":Europe/Vienna", "de"),
            ("Europe/Zurich", "de"),
            ("Europe/Paris", "fr"),
            ("America/Montreal", "fr"),
            ("Europe/Madrid", "es"),
            ("Asia/Shanghai", "zh"),
            ("Asia/Taipei", "zh"),
            ("PRC", "zh"),
            ("Europe/Moscow", "ru"),
            ("Asia/Vladivostok", "ru"),
            ("Europe/Rome", "it"),
            ("Europe/Vatican", "it"),
            ("Europe/Lisbon", "pt"),
            ("America/Sao_Paulo", "pt"),
            ("Brazil/East", "pt"),
            (":/usr/share/zoneinfo/Europe/Kyiv", "uk"),
            ("Europe/Kiev", "uk"),
            ("America/Mexico_City", "es"),
        ):
            with self.subTest(zone=zone):
                for automatic in (None, "", "  ", "auto", " AUTO "):
                    self.assertEqual(expected, i18n.resolve_language(automatic, zone))
                self.assertEqual("en", i18n.resolve_language("invalid", zone))
                for code in ("en", *LANGUAGES):
                    self.assertEqual(
                        code, i18n.resolve_language(f" {code.upper()} ", zone)
                    )

    def test_new_timezones_load_the_shipped_catalog_and_allow_an_override(self):
        for zone, code, menu in (
            ("Asia/Shanghai", "zh", "主菜单"),
            ("Europe/Moscow", "ru", "Главное меню"),
            ("America/Sao_Paulo", "pt", "Menu principal"),
            ("Europe/Rome", "it", "Menu principale"),
            ("Europe/Kyiv", "uk", "Головне меню"),
        ):
            with self.subTest(zone=zone):
                self.language("auto", zone)
                self.assertEqual(i18n.translate("Main Menu"), menu)
                self.language(code, "UTC")
                self.assertEqual(i18n.translate("Main Menu"), menu)
                self.language("en", zone)
                self.assertEqual(i18n.translate("Main Menu"), "Main Menu")
        self.assertEqual("pt", i18n.resolve_language("pt-BR", "Europe/Rome"))
        self.assertEqual("zh", i18n.resolve_language("zh_CN", None))

    def test_unset_language_uses_timezone_in_cli(self):
        self.language("en", "America/Lima")
        del os.environ["QUASARR_LANGUAGE"]
        self.assertEqual("Menú principal", i18n.translate("Main Menu"))

    def test_missing_or_damaged_catalog_falls_back_to_english(self):
        self.language("de")
        with patch("quasarr.i18n.files", side_effect=FileNotFoundError):
            self.assertEqual("Main Menu", i18n.translate("Main Menu"))
        with patch(
            "quasarr.i18n._catalog", return_value={"Test {name}": "Test {other}"}
        ):
            self.assertEqual(
                "Test {name}", i18n.translate("Test {name}", name="{name}")
            )

    def test_host_validation_keeps_the_api_message_in_english(self):
        self.language("fr")
        with patch("quasarr.providers.shared_state.debug") as debug:
            result = shared_state.extract_valid_hostname("xx.invalid", "xx")
        self.assertEqual(
            '"xx.invalid" contains both characters from shorthand "xx". Continuing...',
            result["message"],
        )
        self.assertIn("contient les deux caractères", debug.call_args.args[0])

    def test_site_report_uses_original_message_across_locales(self):
        self.language("es")
        directory = self.enterContext(tempfile.TemporaryDirectory())
        handler = log.configure_error_log(directory)
        self.addCleanup(log.logger.remove, handler)
        with patch("quasarr.providers.hostname_issues._get_db") as database:
            mark_hostname_issue("xx", "session", i18n.LogMessage("Missing credentials"))
        entry = json.loads(database.return_value.update_store.call_args_list[0].args[1])
        self.assertEqual("Missing credentials", entry["error"])
        line = log.error_log_path(directory).read_text(encoding="utf-8")
        self.assertIn(" ERROR/XX session: Missing credentials", line)

    def test_cli_labels_and_action_ids(self):
        for code, menu, status in (
            ("en", "Main Menu", "Paused"),
            ("de", "Hauptmenü", "Pausiert"),
            ("fr", "Menu principal", "En pause"),
            ("es", "Menú principal", "En pausa"),
        ):
            with self.subTest(code=code):
                self.language(code)
                with (
                    patch.object(cli_tester, "IS_TTY", True),
                    patch.object(cli_tester, "MenuSelector") as selector,
                    patch.object(cli_tester, "clear_screen"),
                    patch("sys.argv", ["cli_tester.py", "--key", "synthetic"]),
                    self.assertRaises(SystemExit) as exit_code,
                ):
                    selector.return_value.run.return_value = None
                    cli_tester.run_cli()
                self.assertEqual(0, exit_code.exception.code)
                title, options = selector.call_args.args
                self.assertEqual(menu, title)
                self.assertEqual("search", options[1][1])
                self.assertEqual(status, cli_tester.download_status("Paused"))
                self.assertEqual("custom", cli_tester.download_status("custom"))

    def test_blank_override_uses_timezone(self):
        self.language("")
        self.assertEqual("Hauptmenü", i18n.translate("Main Menu"))

    def test_timezone_selects_cli_help_when_requested(self):
        self.language("auto")
        output = io.StringIO()
        with (
            patch("sys.argv", ["cli_tester.py", "--help"]),
            redirect_stdout(output),
            self.assertRaises(SystemExit),
        ):
            cli_tester.run_cli()
        self.assertIn("Aufruf:", output.getvalue())
        self.assertIn("--test-hostnames", output.getvalue())
