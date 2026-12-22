"""The link checks and mirror choice that self-hosted downloaders share."""

import unittest

from quasarr.downloads.backends.links import choose_mirror, valid_urls

_LINK = "https://files.invalid/Example.txt"


class DownloaderLinkTests(unittest.TestCase):
    def test_mirror_choice(self):
        def chosen(*links):
            return sorted(
                choose_mirror(
                    [
                        {"id": i, "url": f"https://{host}.invalid/{i}", "name": name}
                        | {"online": online}
                        for i, (host, name, online) in enumerate(links, 1)
                    ]
                )
            )

        # several plain files on one hoster belong together
        self.assertEqual(
            chosen(("a", "E01.mkv", "online"), ("a", "E02.mkv", "online")), [1, 2]
        )
        # a mirror another one shows to be short is skipped
        self.assertEqual(
            chosen(
                ("a", "x.part1.rar", "online"),
                ("b", "x.part1.rar", "online"),
                ("b", "x.part2.rar", "online"),
            ),
            [2, 3],
        )
        # verified mirrors win over earlier unchecked ones
        self.assertEqual(chosen(("a", "1", "unknown"), ("b", "x.zip", "online")), [2])
        self.assertEqual(chosen(("a", "1", "unknown"), ("b", "2", "unknown")), [1])
        self.assertEqual(
            chosen(("a", "x.rar", "online"), ("a", "x.r00", "online")), [1, 2]
        )
        self.assertEqual(chosen(("a", "x.7z.002", "online")), [])

    def test_malformed_links_are_refused_and_duplicates_dropped(self):
        self.assertEqual(valid_urls([_LINK, _LINK]), [_LINK])
        for url in ("ftp://files.invalid/a", "https://files.invalid/a b", "https://"):
            self.assertEqual(valid_urls([_LINK, url]), [])


if __name__ == "__main__":
    unittest.main()
