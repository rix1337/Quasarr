# -*- coding: utf-8 -*-

import unittest

from wcwidth import wcswidth

from quasarr.providers.log import _context_replace, _contexts_to_str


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

    def test_every_icon_is_two_columns_wide_so_messages_line_up(self):
        for context, icon in _context_replace.items():
            if icon:
                with self.subTest(context=context):
                    self.assertEqual(2, wcswidth(icon))


if __name__ == "__main__":
    unittest.main()
