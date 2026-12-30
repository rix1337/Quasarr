# -*- coding: utf-8 -*-

import multiprocessing
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from urllib.parse import parse_qs, urlparse

from quasarr.providers import shared_state
from quasarr.providers.utils import generate_download_link
from quasarr.storage import config
from quasarr.storage.config import Config
from quasarr.storage.lock import ProcessLocalFileLock
from quasarr.storage.sqlite_database import DataBase


def _save_key(values, key):
    shared_state.values = values
    Config("API").save("key", key)


class ConfigReadLockTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.configfile = os.path.join(self.tmpdir.name, "Quasarr.ini")
        shared_state.values = {
            "dbfile": os.path.join(self.tmpdir.name, "Quasarr.db"),
            "configfile": self.configfile,
            "internal_address": "http://quasarr.invalid",
        }
        shared_state.lock = None
        Config("API").save("key", "synthetic-key")
        Config("API").get("key")  # the first read loads the encryption key

    def _key_in_link(self, number=0):
        link = generate_download_link(
            shared_state,
            f"Synthetic.Release.{number}",
            f"https://source.invalid/{number}",
            1,
            "",
            "",
            "xx",
        )
        query = parse_qs(urlparse(link).query, keep_blank_values=True)
        return query["apikey"][0]

    def _ini(self):
        with open(self.configfile, encoding="utf-8") as f:
            return f.read()

    def _write_ini(self, content):
        with open(self.configfile, "w", encoding="utf-8") as f:
            f.write(content)

    def _locks_taken(self, read, count):
        acquired = []
        original = ProcessLocalFileLock.acquire

        def counted(lock, *args, **kwargs):
            acquired.append(lock.lock_file)
            return original(lock, *args, **kwargs)

        with (
            mock.patch.object(ProcessLocalFileLock, "acquire", counted),
            ThreadPoolExecutor(8) as pool,
        ):
            return set(pool.map(read, range(count))), acquired

    def test_release_links_do_not_take_the_config_lock(self):
        self.assertEqual(
            ({"synthetic-key"}, []), self._locks_taken(self._key_in_link, 200)
        )

    def test_hostname_reads_do_not_take_the_config_lock(self):
        Config("Hostnames").save("al", "source.invalid")

        self.assertEqual(
            ({"source.invalid"}, []),
            self._locks_taken(lambda _: Config("Hostnames").get("al"), 50),
        )

    def test_missing_section_created_in_parallel_keeps_a_saved_value(self):
        def create_and_save(number):
            settings = Config("Settings")
            if not number:
                settings.save("internal_address", "http://quasarr.invalid")

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(create_and_save, range(8)))

        self.assertEqual(
            "http://quasarr.invalid", Config("Settings").get("internal_address")
        )
        self.assertEqual("synthetic-key", Config("API").get("key"))

    def test_key_changed_by_another_process_is_in_the_next_link(self):
        self.assertEqual("synthetic-key", self._key_in_link())

        process = multiprocessing.get_context("spawn").Process(
            target=_save_key, args=(dict(shared_state.values), "rotated-key")
        )
        process.start()
        process.join(60)
        self.assertEqual(0, process.exitcode)

        self.assertEqual("rotated-key", self._key_in_link())

    def test_plaintext_key_is_encrypted_by_the_first_link(self):
        self._write_ini("[API]\nkey = plain-key\n")

        self.assertEqual("plain-key", self._key_in_link())
        self.assertIn("secret|", self._ini())
        self.assertNotIn("plain-key", self._ini())
        self.assertEqual("plain-key", self._key_in_link())

    def test_undecryptable_key_is_reported_unset_and_kept(self):
        before = self._ini()
        secrets = DataBase("secrets")
        secrets.delete("key")
        secrets.delete("iv")
        # with no cached encryption key, then with one that does not match
        config._encryption_params.clear()
        for _ in range(2):
            self.assertEqual("", self._key_in_link())
            self.assertEqual(before, self._ini())

    def test_missing_section_reads_as_unset(self):
        self._write_ini("")

        self.assertEqual("", self._key_in_link())
        self.assertIn("[API]", self._ini())


if __name__ == "__main__":
    unittest.main()
