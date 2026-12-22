# -*- coding: utf-8 -*-

import unittest
from pathlib import Path

from wcwidth import wcswidth

from quasarr.providers.log import _context_replace, _contexts_to_str, get_logger

PACKAGE = Path(__file__).resolve().parents[1] / "quasarr"


def label(module):
    return _contexts_to_str(module.split("."))


class TemplateLogLabelTests(unittest.TestCase):
    def test_template_package_modules_log_like_their_site_modules(self):
        self.assertEqual(
            label("quasarr.search.sources.xy"),
            label("quasarr.search.sources.templates.xy.search"),
        )
        self.assertEqual(
            label("quasarr.downloads.sources.xy"),
            label("quasarr.search.sources.templates.xy.download"),
        )
        self.assertEqual(("🔍🧲", "XY"), label("quasarr.search.sources.templates.xy"))

    def test_other_modules_keep_their_labels(self):
        self.assertEqual(("🔍🧲", "XY"), label("quasarr.search.sources.xy"))
        self.assertEqual(("🌌", ""), label("quasarr"))
        self.assertEqual(("🔌🧰", ""), label("quasarr.providers.utils"))

    def test_downloaders_and_native_api_have_a_short_label(self):
        labels = {}
        for path in ("downloads/backends", "downloads/packages", "api/native"):
            for file in (PACKAGE / path).glob("*.py"):
                parts = file.relative_to(PACKAGE.parent).with_suffix("").parts
                module = ".".join(parts).removesuffix(".__init__")
                source = file.read_text(encoding="utf-8")
                if "from quasarr.providers.log import" in source:
                    labels[module] = get_logger(module).logger_alt._options[-1]
        self.assertIn("quasarr.downloads.backends.haul", labels)
        self.assertIn("quasarr.downloads.backends.pyload", labels)
        for module, extra in labels.items():
            self.assertTrue(extra["context"], module)
            self.assertNotRegex(extra["context"], "[a-z]", module)

    def test_every_icon_is_two_columns_wide_so_messages_line_up(self):
        for context, icon in _context_replace.items():
            if icon:
                with self.subTest(context=context):
                    self.assertEqual(2, wcswidth(icon))


if __name__ == "__main__":
    unittest.main()
