# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337
"""Config wrapper for Quasarr.ini.

Locking contract:
- Write paths (save, save_many, delete, prune_unsupported_keys) take the
  module-level `lock`. So does `__init__` when it writes defaults for a
  missing section.
- Reads that cannot write take no lock: every write replaces the ini
  atomically, so they see one complete file. Searches read hostnames and the
  API key from many threads at once, and a blocked FileLock sleeps 50 ms.
- get() and get_many() take the lock when a plaintext secret has to be
  encrypted or the encryption key is not loaded yet. They use the snapshot
  loaded at __init__ time. Concurrent writes by other processes are
  not visible to long-lived Config instances; construct fresh
  instances per logical operation if cross-process freshness matters.
- Lock order: the config lock may be held while acquiring the
  database lock (via `_get_encryption_params` -> `DataBase`). Never
  the reverse. See `sqlite_database.py`.
- Methods that mutate `self._config` from disk must replace it with a
  fresh `RawConfigParser()` before reading; `configparser.read()`
  merges rather than replaces, so deletions by other processes would
  otherwise be reverted on writeback.
- All ini writes go through `_write_ini_atomically` (temp file +
  `os.replace`). The lock serializes read-modify-write between
  processes; the atomic replace guarantees no observer, including a
  process killed mid-write or a reader outside the lock, ever sees a
  truncated Quasarr.ini.
"""

import base64
import configparser
import contextlib
import hmac
import os
import re
import shutil
import tempfile
import threading

from Cryptodome.Cipher import AES
from Cryptodome.Random import get_random_bytes
from Cryptodome.Util.Padding import pad, unpad

from quasarr.i18n import translate
from quasarr.providers import shared_state
from quasarr.providers.log import error, info, warn
from quasarr.search.sources.helpers import get_hostnames
from quasarr.storage.lock import get_lock, with_lock
from quasarr.storage.sqlite_database import DataBase

lock = get_lock("config")


def _write_ini_atomically(configfile, config):
    """Replace the ini in one step instead of truncating it in place.

    `open(path, "w")` empties the file before the new content lands, so a
    process killed inside that window leaves a truncated Quasarr.ini and any
    reader outside the file lock can observe one. Writing to a sibling temp
    file and `os.replace()`-ing it in guarantees every observer sees either
    the complete old or the complete new file; the file lock still serializes
    the read-modify-write itself.
    """
    directory = os.path.dirname(os.path.abspath(configfile))
    fd, tmp_path = tempfile.mkstemp(prefix=".Quasarr.ini.", dir=directory)
    try:
        with os.fdopen(fd, "w") as handle:
            config.write(handle)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_path, os.stat(configfile).st_mode)
        except OSError:
            pass  # first write: no existing file to copy permissions from
        os.replace(tmp_path, configfile)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp_path)
        raise


# the key never changes once stored, so each process reads it once per database.
# Config also files it under its ini path, which is set together with the
# database path: looking up the latter asks the manager process every time
_encryption_params = {}


def _get_encryption_params():
    dbfile = shared_state.values.get("dbfile")
    cached = _encryption_params.get(dbfile)
    if cached:
        return cached
    secrets = DataBase("secrets")
    crypt_key = secrets.retrieve("key")
    crypt_iv = secrets.retrieve("iv")
    if crypt_iv and crypt_key:
        params = base64.b64decode(crypt_key), base64.b64decode(crypt_iv)
    else:
        crypt_key = get_random_bytes(32)
        crypt_iv = get_random_bytes(16)
        secrets.update_store("key", base64.b64encode(crypt_key).decode())
        secrets.update_store("iv", base64.b64encode(crypt_iv).decode())
        params = crypt_key, crypt_iv
    _encryption_params[dbfile] = params
    return params


@with_lock(lock)
def browser_action_secret():
    """Bind forms to this installation, independently of the public API key."""
    key, _ = _get_encryption_params()
    return hmac.digest(key, b"quasarr/browser-actions/v1", "sha256")


def native_release_secret():
    """Key for native API release identifiers, bound to this installation."""
    key, _ = _get_encryption_params()
    return hmac.digest(key, b"quasarr/native-releases/v1", "sha512")


# Quasarr.ini parsed once per process and kept until the file changes; every
# write replaces the file atomically, so its inode, mtime and size tell when
# this or another process changed it
_parsed_ini = {"stamp": None, "parser": None}
_parsed_ini_lock = threading.Lock()


def _ini_stamp(configfile):
    try:
        stat = os.stat(configfile)
    except OSError:
        return None
    return configfile, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


def _read_ini(configfile):
    """A parser of the current Quasarr.ini; callers must not change it."""
    stamp = _ini_stamp(configfile)
    with _parsed_ini_lock:
        if stamp is not None and _parsed_ini["stamp"] == stamp:
            return _parsed_ini["parser"]
        parser = configparser.RawConfigParser()
        parser.read(configfile)
        _parsed_ini.update(stamp=stamp, parser=parser)
        return parser


def encrypt_secret(value: str) -> str:
    """Encrypt a value stored outside Quasarr.ini with the config secret key."""
    crypt_key, crypt_iv = _get_encryption_params()
    cipher = AES.new(crypt_key, AES.MODE_CBC, crypt_iv)
    return base64.b64encode(
        cipher.encrypt(pad(value.encode("utf-8"), AES.block_size))
    ).decode()


def decrypt_secret(token: str, configfile: str | None = None) -> str:
    """Reverse encrypt_secret; raises when the key does not match."""
    params = _encryption_params.get(configfile) or _get_encryption_params()
    if configfile:
        _encryption_params[configfile] = params
    crypt_key, crypt_iv = params
    cipher = AES.new(crypt_key, AES.MODE_CBC, crypt_iv)
    return unpad(cipher.decrypt(base64.b64decode(token)), AES.block_size).decode(
        "utf-8"
    )


class Config(object):
    _DEFAULT_CONFIG = {
        "API": [
            ("key", "secret", ""),
        ],
        "JDownloader": [
            ("user", "secret", ""),
            ("password", "secret", ""),
            ("device", "str", ""),
        ],
        "Downloader": [
            ("backend", "str", ""),
            ("haul_url", "str", ""),
            ("haul_token", "secret", ""),
            ("haul_done_dir", "str", ""),
            ("pyload_url", "str", ""),
            ("pyload_token", "secret", ""),
            ("pyload_done_dir", "str", ""),
        ],
        "Settings": [
            ("hostnames_url", "secret", ""),
            ("internal_address", "str", ""),
        ],
        "Hostnames": [(hostname, "secret", "") for hostname in get_hostnames()],
        "Radarr": [
            ("url", "str", ""),
            ("api_key", "secret", ""),
        ],
        "Sonarr": [
            ("url", "str", ""),
            ("api_key", "secret", ""),
        ],
        "Notifications": [
            ("discord_webhook", "secret", ""),
            ("telegram_bot_token", "secret", ""),
            ("telegram_chat_id", "secret", ""),
            ("pushover_api_token", "secret", ""),
            ("pushover_user_key", "secret", ""),
            ("slack_bot_token", "secret", ""),
            ("slack_channel_id", "secret", ""),
        ],
        "SponsorsHelper": [
            ("github_token", "secret", ""),
            ("twocaptcha", "secret", ""),
            ("deathbycaptcha", "secret", ""),
        ],
        "AL": [("user", "secret", ""), ("password", "secret", "")],
        "BX": [("user", "secret", ""), ("password", "secret", "")],
        "DD": [("user", "secret", ""), ("password", "secret", "")],
        "DL": [("user", "secret", ""), ("password", "secret", "")],
        "NX": [("user", "secret", ""), ("password", "secret", "")],
        "JUNKIES": [("user", "secret", ""), ("password", "secret", "")],
    }

    def __init__(self, section, *, create=True):
        self._configfile = shared_state.values["configfile"]
        self._section = section
        self._config = configparser.RawConfigParser()

        try:
            self._config = _read_ini(self._configfile)
            if create and not self._config.has_section(self._section):
                self._set_default_config(self._section)
        except configparser.DuplicateSectionError:
            print(translate("Duplicate Section in Config File"))
            raise
        except Exception as e:
            print(translate("Unknown error while reading config file: {e}", e=e))
            raise

    @with_lock(lock)
    def _set_default_config(self, section):
        # never change the shared parser: add the section to a fresh one
        self._config = configparser.RawConfigParser()
        self._config.read(self._configfile)
        if self._config.has_section(section):
            return  # another thread or process added it before we got the lock
        self._config.add_section(section)
        for key, _key_type, value in self._DEFAULT_CONFIG[section]:
            self._config.set(section, key, value)

        _write_ini_atomically(self._configfile, self._config)

    @classmethod
    def _get_supported_keys(cls, section):
        return {
            key.lower()
            for key, _key_type, _value in cls._DEFAULT_CONFIG.get(section, [])
        }

    @classmethod
    def _build_unsupported_key_plan(cls, config):
        prune_plan = {}
        for section in config.sections():
            supported_keys = cls._get_supported_keys(section)
            # Older versions stored an external solver URL here; drop it so the
            # removed setting cannot be mistaken for live configuration.
            if section == "FlareSolverr":
                if config.has_option(section, "url"):
                    prune_plan[section] = ["url"]
                continue
            if not supported_keys:
                continue

            unsupported_keys = sorted(
                key
                for key in config.options(section)
                if key.lower() not in supported_keys
            )
            if unsupported_keys:
                prune_plan[section] = unsupported_keys

        return prune_plan

    @classmethod
    @with_lock(lock)
    def prune_unsupported_keys(cls, configfile):
        config = configparser.RawConfigParser()

        config.read(configfile)

        prune_plan = cls._build_unsupported_key_plan(config)
        if not prune_plan:
            return {}

        backupfile = f"{configfile}.bak"
        try:
            shutil.copy2(configfile, backupfile)
        except Exception as e:
            warn(
                translate(
                    'Unsupported INI key cleanup skipped: could not create backup "{backupfile}": {e}',
                    backupfile=backupfile,
                    e=e,
                )
            )
            return {}

        for section, keys in prune_plan.items():
            for key in keys:
                config.remove_option(section, key)

        try:
            _write_ini_atomically(configfile, config)

            verify_config = configparser.RawConfigParser()
            verify_config.read(configfile)
            for section, keys in prune_plan.items():
                if not verify_config.has_section(section):
                    raise ValueError(f'Missing section "{section}" after cleanup')
                if any(verify_config.has_option(section, key) for key in keys):
                    raise ValueError(
                        f'Unsupported keys remain in "{section}" after cleanup'
                    )
        except Exception as e:
            shutil.copy2(backupfile, configfile)
            warn(
                translate(
                    "Unsupported INI key cleanup failed verification and was reverted: {e}",
                    e=e,
                )
            )
            return {}

        removed_count = sum(len(keys) for keys in prune_plan.values())
        info(
            translate(
                'Pruned {removed_count} unsupported INI keys. Backup saved to "{backupfile}".',
                removed_count=removed_count,
                backupfile=backupfile,
            )
            if removed_count != 1
            else translate(
                'Pruned {removed_count} unsupported INI key. Backup saved to "{backupfile}".',
                removed_count=removed_count,
                backupfile=backupfile,
            )
        )
        return prune_plan

    def _set_to_config(self, section, values):
        # Re-sync under outer lock. configparser.read() merges into the
        # existing parser, so keys removed by other processes would survive
        # in memory and get revived on writeback. Use a fresh parser.
        config = configparser.RawConfigParser()
        config.read(self._configfile)
        if not config.has_section(section):
            config.add_section(section)
        secret_keys = {
            key
            for key, key_type, _ in self._DEFAULT_CONFIG[section]
            if key_type == "secret"
        }
        for key, value in values.items():
            if key in secret_keys and value:
                value = "secret|" + encrypt_secret(value)
            config.set(section, key, value)
        self._config = config  # complete, for readers that hold no lock
        self._write_config()

    def _read_config(self, section):
        if not self._config.has_section(section):
            return []
        return [
            (key, "", self._config.get(section, key))
            for key in self._config.options(section)
        ]

    def _write_config(self):
        _write_ini_atomically(self._configfile, self._config)

    def _get_from_config(self, scope, key):
        res = [param[2] for param in scope if param[0] == key]
        if not res:
            res = [
                param[2]
                for param in self._DEFAULT_CONFIG[self._section]
                if param[0] == key
            ]
        if [
            param
            for param in self._DEFAULT_CONFIG[self._section]
            if param[0] == key and param[1] == "secret"
        ]:
            value = res[0].strip("'\"")
            if value.startswith("secret|"):
                try:
                    return decrypt_secret(value[7:], self._configfile)
                except ValueError as e:
                    # The key lives in Quasarr.db, so an ini restored without its
                    # matching database decrypts to garbage. Report it as unset
                    # instead of raising: setup then asks for the value again,
                    # rather than the process dying in the Docker restart loop.
                    # The stored ciphertext is left untouched so restoring the
                    # right Quasarr.db still recovers the value.
                    error(
                        translate(
                            'Could not decrypt "{key}" in section "{_section}" of Quasarr.ini: {e}. It was encrypted with a different Quasarr.db. Restore the Quasarr.db that belongs to this Quasarr.ini, or set the value again in the Web UI.',
                            key=key,
                            _section=self._section,
                            e=e,
                        )
                    )
                    return ""
            else:  ## Loaded value is not encrypted, return as is
                if len(value) > 0:
                    self.save(key, value)
                return value
        elif [
            param
            for param in self._DEFAULT_CONFIG[self._section]
            if param[0] == key and param[1] == "bool"
        ]:
            return True if len(res) and res[0].strip("'\"").lower() == "true" else False
        else:
            return res[0].strip("'\"") if len(res) > 0 else False

    def save(self, key, value):
        self.save_many({key: value})

    @with_lock(lock)
    def save_many(self, values):
        self._set_to_config(self._section, values)

    def has_stored_value(self, key):
        """A missing value may be initialized. An unreadable one must be preserved."""
        return bool(self._config.get(self._section, key, fallback="").strip("'\""))

    def _read_may_write(self, keys):
        """Whether reading keys encrypts a plaintext secret or creates the key."""
        for key, key_type, _ in self._DEFAULT_CONFIG[self._section]:
            if key_type != "secret" or key not in keys:
                continue
            value = self._config.get(self._section, key, fallback="").strip("'\"")
            if value and not (
                value.startswith("secret|") and self._configfile in _encryption_params
            ):
                return True
        return False

    def get(self, key):
        return self.get_many([key])[key]

    def get_many(self, keys):
        keys = list(keys)
        with lock if self._read_may_write(keys) else contextlib.nullcontext():
            scope = self._read_config(self._section)
            return {key: self._get_from_config(scope, key) for key in keys}

    @with_lock(lock)
    def delete(self, key):
        # Re-sync under outer lock. configparser.read() merges into the
        # existing parser, so keys removed by other processes would survive
        # in memory and get revived on writeback. Use a fresh parser.
        config = configparser.RawConfigParser()
        config.read(self._configfile)
        removed = config.has_option(self._section, key)
        if removed:
            config.remove_option(self._section, key)
        self._config = config  # complete, for readers that hold no lock
        if removed:
            self._write_config()
        return


def get_clean_hostnames(shared_state):
    hostnames = Config("Hostnames")
    set_hostnames = {}

    def clean_up_hostname(host, strg, hostnames):
        if strg and "/" in strg:
            strg = strg.replace("https://", "").replace("http://", "")
            strg = re.findall(r"([a-z-.]*\.[a-z]*)", strg)[0]
            hostnames.save(host, strg)
        if strg and re.match(r".*[A-Z].*", strg):
            hostnames.save(host, strg.lower())
        return strg

    for name in shared_state.values["sites"]:
        name = name.lower()
        hostname = clean_up_hostname(name, hostnames.get(name), hostnames)
        if hostname:
            set_hostnames[name] = hostname

    return set_hostnames
