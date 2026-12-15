import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont

from quasarr.search.sources.templates.dl import download, password_image


def post(label, image):
    return f"""<article class="message--post"><div class="bbWrapper">
        <a href="https://filecrypt.invalid/Container/abc.html">Download</a>
        Passwort:<br>
        <div class="bbCodeSpoiler">
          <button>Spoiler: <span class="bbCodeSpoiler-button-title">{label}</span></button>
          <div class="bbCodeSpoiler-content">
            <img class="bbImage" src="https://image.invalid/{image}.png">
          </div>
        </div></div></article>"""


class PasswordImageTests(unittest.TestCase):
    def test_reads_pixels_without_filename_or_external_ocr(self):
        for word in (
            "VECTOR",
            "SUMMER",
            "ZEBRA",
            "vector",
            "VeCtOr",
            "vEcToR",
            "lowercase",
            "MiXeD42",
            "oO0",
            "PaSsWoRd",
        ):
            with self.subTest(word=word):
                image = Image.new("RGB", (192, 52), "#460b02")
                ImageDraw.Draw(image).text(
                    (12, 4), word, font=ImageFont.load_default(size=28), fill="#ffef80"
                )
                self.assertEqual(word, password_image.recognize(image))
        self.assertEqual("", password_image.recognize(Image.new("L", (120, 40))))

    def test_only_selected_password_spoiler_is_read(self):
        state = SimpleNamespace(
            values={"config": lambda _: {"dl": "source.invalid"}, "user_agent": "Test"}
        )
        page = post("pw", "offline") + post("pw", "selected")
        with (
            patch.object(download, "retrieve_and_validate_session", return_value=True),
            patch.object(
                download,
                "fetch_via_requests_session",
                return_value=SimpleNamespace(status_code=200, text=page),
            ),
            patch.object(
                download,
                "generate_status_url",
                return_value="https://status.invalid/ok",
            ),
            patch.object(
                download,
                "check_links_online_status",
                side_effect=[[], [["url", "mirror"]]],
            ),
            patch.object(
                download, "read_password_image", return_value="VeCtOr"
            ) as read,
        ):
            result = download.Source().get_download_links(
                state, "https://source.invalid/thread/", [], "Sample", ""
            )
            self.assertEqual("VeCtOr", result["password"])
            read.assert_called_once_with("https://image.invalid/selected.png", "Test")

    def test_text_no_password_unrelated_spoiler_and_failed_image(self):
        with patch.object(download, "read_password_image", return_value="") as read:
            for html, expected in (
                ("Password: Abc123", "Abc123"),
                ("Kein Passwort", ""),
                (post("NFO", "other"), "www.source.invalid"),
                (post("pw", "broken"), "www.source.invalid"),
            ):
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(
                    expected,
                    download._extract_password_from_post(
                        soup, "source.invalid", "Test"
                    ),
                )
            read.assert_called_once_with("https://image.invalid/broken.png", "Test")
