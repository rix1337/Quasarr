"""The link checks and mirror choice that self-hosted downloaders share."""

import unittest

from quasarr.downloads.backends.links import choose_mirror, valid_urls

_LINK = "https://files.invalid/Example.txt"


class DownloaderLinkTests(unittest.TestCase):
    def test_a_file_grouped_by_haul_counts_for_every_hoster_that_has_it(self):
        def download(id, name, main, mirror=None, online="online"):
            def link(host, state):
                url = f"https://{host}.invalid/{id}"
                return {"url": url, "pluginId": host, "online": state}

            mirrors = [link(mirror, online)] if mirror else []
            return {"id": id, "name": name, "mirrors": mirrors} | link(main, "online")

        first, second, third = (f"R.part{number}.rar" for number in (1, 2, 3))
        # the first hoster lacks files, the second has them all, partly as mirrors
        downloads = [
            download(1, first, "a", "b"),
            download(2, second, "b"),
            download(3, third, "b"),
        ]
        self.assertEqual(choose_mirror(downloads), {1, 2, 3})
        # a dead mirror does not complete a hoster
        downloads = [
            download(1, first, "a", "b", online="offline"),
            download(2, second, "b"),
            download(3, third, "a", "b"),
        ]
        self.assertEqual(choose_mirror(downloads), set())
        # nor does it let the shorter hoster pass, even without a gap in the numbers
        downloads = [
            download(1, first, "a", "b"),
            download(2, second, "b"),
            download(3, third, "b") | {"online": "offline"},
        ]
        self.assertEqual(choose_mirror(downloads), set())
        downloads[1]["online"] = "offline"
        self.assertEqual(choose_mirror(downloads), set())
        # a file that only the other hoster has is left out
        extra = download(4, second, "a")
        downloads = [download(1, first, "b", "a"), extra, download(5, second, "b")]
        self.assertEqual(choose_mirror(downloads), {1, 5})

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

        def unchecked(host, *names):
            return [(host, name, None) for name in names]

        first, second, third = (f"R.part{number}.rar" for number in (1, 2, 3))
        full = unchecked("b", first, second, third)
        # unchecked names show a gap, or that another mirror has more files
        self.assertEqual(chosen(*unchecked("a", first, third), *full), [3, 4, 5])
        self.assertEqual(chosen(*unchecked("a", first), *full), [2, 3, 4])
        self.assertEqual(chosen(*unchecked("a", first, third, "R.nfo")), [])
        self.assertEqual(chosen(*unchecked("a", "x.7z.002")), [])
        # an unchecked volume completes the online ones
        self.assertEqual(
            chosen(("a", first, "online"), ("a", second, None), ("a", third, "online")),
            [1, 2, 3],
        )
        # a link that does not name its file may be the missing volume, but only one
        for opaque in ("d41d8cd9", "https://a.invalid/f/R.part9.rar", "file.html"):
            with self.subTest(opaque=opaque):
                self.assertEqual(
                    chosen(*unchecked("a", first, third, opaque), *full), [1, 2, 3]
                )
                self.assertEqual(
                    chosen(*unchecked("a", first, "R.part4.rar", opaque)), []
                )
                # nor does it show that the other mirror is short
                self.assertEqual(
                    chosen(*unchecked("a", first), *unchecked("b", first, opaque)), [1]
                )
        # equal mirrors keep the submission order
        self.assertEqual(
            chosen(*unchecked("a", first, second), *unchecked("b", first, second)),
            [1, 2],
        )
        # unchecked names never outweigh a verified mirror
        self.assertEqual(
            chosen(*unchecked("a", first, second), ("b", first, "online")), [3]
        )

    def test_malformed_links_are_refused_and_duplicates_dropped(self):
        self.assertEqual(valid_urls([_LINK, _LINK]), [_LINK])
        for url in ("ftp://files.invalid/a", "https://files.invalid/a b", "https://"):
            self.assertEqual(valid_urls([_LINK, url]), [])


if __name__ == "__main__":
    unittest.main()
