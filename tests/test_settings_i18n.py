"""Every text of the overview and the settings pages has a catalog entry in each language."""

import json
import re
import unittest

from test_sites_i18n import (
    CODE,
    LANGUAGES,
    ROOT,
    STATIC,
    catalogs,
    is_code,
    known_ids,
    literals,
)

from quasarr.web.settings import SECTIONS, settings_status

SETTINGS_JS = ("settings", "overview", "settings-status")
# Names of services and products: shown as they are in every language.
NAMES = {
    "JDownloader",
    "Haul",
    "pyLoad",
    "QuasarrCompanion",
    "Radarr",
    "Sonarr",
    "Quasarr",
    "Discord",
    "Slack",
}
# Event names, element ids and CSS states that the scripts build or compare.
CODE_WORDS = {
    "-silent", "-status", "-save-status", "ApiKey", "ClearBtn", "SaveBtn", "Url", "center",
    "application/x-www-form-urlencoded", "confirmRegenerateApiKey", "crypter-status",
    "crypters", "fs-status", "fsClearBtn", "fsUrl", "jdClearBtn", "jd-pass", "jd-save-status",
    "jd-status", "jd-user", "notification-discord-webhook", "notification-pushover-token",
    "notification-pushover-user-key", "notification-save-status",
    "slack", "notification-slack-token", "notification-slack-channel-id",
    "notification-telegram-chat-id", "notification-telegram-token", "notifications",
    "radarr", "radio", "sonarr", "tile-packages", "timeout-slow-mode-status", "timeouts",
    "verifyJDCredentials", "tile-sites", "change", "copy", "ok", "pageshow", "primary", "start", "warn",
    "visibilitychange", "arr-connection-status",
    "button:disabled", "haul", "haul-form", "haul-status", "save-haul", "select-haul", "select-jdownloader", "pyload", "jd-device", "pushover", "-webkit-text-security", "disc",
}  # fmt: skip


def status_keys():
    """Every line the status function can produce, over the states it distinguishes."""
    base = {
        "jd_status": {"connected": False, "device_name": ""},
        "jd_user": "",
        "requirements": [],
        "radarr_ok": False,
        "sonarr_ok": False,
        "crypters_enabled": {},
        "notification_settings": {},
        "timeout_slow_mode_settings": {},
    }
    variants = [
        {},
        {"jd_user": "user", "crypters_enabled": {"fc": False}},
        {"jd_status": {"connected": True, "device_name": "box"}},
        {"radarr_ok": True},
        {"sonarr_ok": True},
        {"notification_settings": {"discord_webhook": "https://hook.invalid"}},
        {"timeout_slow_mode_settings": {"search": True}},
        {"timeout_slow_mode_settings": {"search": True, "feed": True}},
        {"requirements": [{"key": "AB", "name": "AB", "missing": ["Radarr"]}]},
        {
            "requirements": [
                {"key": "AB", "name": "AB", "missing": ["Radarr or Sonarr"]},
                {"key": "CD", "name": "CD", "missing": ["Radarr"]},
            ]
        },
    ]
    for backend, name in (("haul", "Haul"), ("pyload", "pyLoad")):
        for ready in (True, False):
            health = {"ready": ready, "reason": f"{name} unavailable"}
            variants.append(
                {
                    "downloader_status": {
                        "selected": backend,
                        "backends": {backend: health},
                    }
                }
            )
    keys = set()
    for variant in variants:
        for entry in settings_status({**base, **variant}).values():
            keys.add(entry["key"])
            keys.add(entry["page_key"])
    return keys


def python_texts():
    texts = {title for _, _, title in SECTIONS} | status_keys()
    texts |= {"Previous and next section", "Connections", "Your apps", "Downloads"}
    texts |= {
        f"{name}: deliver silently" for name in ("Discord", "Telegram", "Pushover")
    }
    texts |= {
        "Downloads use this device when JDownloader is selected.",
        "Device",
        "Values",
        "In Radarr, Sonarr or Lidarr",
        "In Magazarr",
        "Title lookup",
        "Use",
        "Channels",
    }
    texts |= {f"{name} sends" for name in ("Discord", "Telegram", "Pushover")}
    for name in ("settings.py", "overview.py"):
        source = (ROOT / "web" / name).read_text(encoding="utf-8")
        texts.update(m.strip() for m in re.findall(r"data-ui[^>]*>([^<{]+)<", source))
        texts.update(re.findall(r'(?:line|message)\(\s*"([^"]+)"', source))
        texts.update(re.findall(r"message\('([^']+)'", source))
        texts.update(re.findall(r"<button[^>]*>([A-Za-z][^<{]*)</button>", source))
        texts.update(re.findall(r'_action\(\s*[^,]+,\s*"([^"]+)"', source))
        texts.update(re.findall(r'_field\(\s*"[\w-]+",\s*"([^"]+)"', source))
        texts.update(re.findall(r'group\(\s*\[?[^"]*?\]?,\s*"([^"]+)"', source))
        for pair in re.findall(r'"([^"]+)" if pending else "([^"]+)"', source):
            texts.update(pair)
    return texts


def script_texts():
    names = known_ids()
    texts = set()
    for name in SETTINGS_JS:
        for text in literals((STATIC / f"{name}.js").read_text(encoding="utf-8")):
            if re.search("[A-Za-z]", text) and not is_code(text, names):
                texts.add(text)
    return texts


class SettingsCatalogTests(unittest.TestCase):
    def test_every_text_of_the_settings_pages_is_in_each_language(self):
        texts = python_texts() | script_texts()
        texts = {
            t
            for t in texts
            if re.search("[A-Za-z]{2}", t) and not {t} & (CODE | NAMES | CODE_WORDS)
        }
        self.assertGreater(len(texts), 40)
        self.maxDiff = None
        for language, catalog in catalogs().items():
            missing = sorted(text for text in texts if text not in catalog)
            self.assertEqual([], missing, f"missing in {language}.json")

    def test_status_lines_keep_their_placeholders_in_every_language(self):
        for language, catalog in catalogs().items():
            for key in status_keys():
                self.assertEqual(
                    sorted(re.findall(r"\{\w+\}", key)),
                    sorted(re.findall(r"\{\w+\}", catalog[key])),
                    (language, key),
                )

    def test_translations_keep_placeholders_and_names(self):
        """Machine translation used to drop fields and misspell names such as CAPTCHA."""
        folders = (ROOT / "i18n", ROOT / "web" / "static" / "i18n")
        for folder in folders:
            for path in sorted(folder.glob("*.json")):
                catalog = json.loads(path.read_text(encoding="utf-8"))
                for key, text in catalog.items():
                    with self.subTest(file=str(path.relative_to(ROOT)), key=key):
                        self.assertEqual(
                            sorted(re.findall(r"\{\w+\}", key)),
                            sorted(re.findall(r"\{\w+\}", text)),
                        )
                        if path.stem not in ("ru", "uk", "zh"):
                            continue
                        # Latin words in these languages are names from the source text.
                        words = re.findall(
                            r"[A-Za-z]{3,}", re.sub(r"\{\w+\}", "", text)
                        )
                        source = f"{key} captcha".lower()
                        self.assertEqual(
                            [], [word for word in words if word.lower() not in source]
                        )

    def test_the_page_offers_every_shipped_language(self):
        from quasarr.web import header

        self.assertCountEqual(
            ("en", *LANGUAGES), re.findall(r'<option value="([a-z]+)"', header())
        )


if __name__ == "__main__":
    unittest.main()
