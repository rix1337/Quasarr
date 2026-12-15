"""Read a single line of case-sensitive text from a DL password image."""

from functools import lru_cache
from io import BytesIO
from itertools import groupby
from string import ascii_letters, digits
from urllib.parse import urlparse

import requests
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat

from quasarr.constants import DOWNLOAD_REQUEST_TIMEOUT_SECONDS

_MAX_BYTES = 256 * 1024


def _glyph(image, line_height):
    # Preserve the size clues that disappear when matching normalized shapes,
    # particularly for pairs such as C/c, O/o and X/x.
    ink = image.crop(image.getbbox())
    shape = ink.resize((20, 24), Image.Resampling.BILINEAR)
    return shape, ink.width / ink.height, ink.height / line_height


@lru_cache(maxsize=1)
def _alphabet():
    font = ImageFont.load_default(size=28)
    _, top, _, bottom = font.getbbox("H")
    letters = {}
    for letter in ascii_letters + digits:
        canvas = Image.new("L", (48, 48))
        ImageDraw.Draw(canvas).text((0, 0), letter, font=font, fill=255)
        letters[letter] = _glyph(
            canvas.point(lambda value: 255 if value > 128 else 0), bottom - top
        )
    return letters


def _match(image):
    shape, aspect, height = _glyph(image, image.height)
    # Allow small differences between fonts, but penalize merging narrow letters.
    return min(
        (
            ImageStat.Stat(ImageChops.difference(shape, ref)).mean[0]
            + 90 * max(0, abs(aspect - ref_aspect) - 0.15)
            + 55 * abs(height - ref_height),
            char,
        )
        for char, (ref, ref_aspect, ref_height) in _alphabet().items()
    )


def _cuts(mask, middle):
    width = mask.width
    columns, _ = mask.getprojection()
    ink = [
        sum(middle.crop((x, 0, x + 1, middle.height)).get_flattened_data()) // 255
        for x in range(width)
    ]
    cuts = [0, width]
    for filled, positions in groupby(range(width), key=lambda x: bool(ink[x])):
        if not filled:
            gap = list(positions)
            if gap[0] and gap[-1] < width - 1:
                gap = [x for x in gap if not columns[x]] or gap
                cuts.append((gap[0] + gap[-1] + 1) // 2)
    # Lowercase letters can touch at the tips even without serifs.
    for x in range(1, width - 1):
        if 0 < ink[x] <= 2 and ink[x] < min(ink[x - 1], ink[x + 1]):
            cuts.append(x)
    return sorted(cuts)


def recognize(image):
    mask = image.convert("L").point(lambda value: 255 if value > 128 else 0)
    mask = mask.crop(mask.getbbox())
    width, height = mask.size
    if not 8 <= height <= 96 or not height <= width <= 32 * height:
        return ""

    # Ignore top and bottom serifs when locating gaps. A U or O also has
    # an internal gap, so choose the cheapest complete sequence of glyphs.
    inset = max(1, height // 10)
    middle = mask.crop((0, inset, width, height - inset))
    cuts = _cuts(mask, middle)
    if not 3 <= len(cuts) <= 100:
        return ""

    best = {0: (0, "")}
    for end in cuts[1:]:
        for start, (cost, prefix) in list(best.items()):
            if not 0.14 * height <= end - start <= 1.95 * height:
                continue
            bounds = middle.crop((start, 0, end, middle.height)).getbbox()
            if not bounds:
                continue
            # Prefer the intact glyph. Cropping to the middle strokes helps
            # with overlapping serifs but can turn a T into an I.
            tile = mask.crop((start, 0, end, height))
            error, letter = _match(tile)
            left, _, right, _ = bounds
            if (left, right) != tile.getbbox()[::2]:
                trimmed_error, alternative = _match(tile.crop((left, 0, right, height)))
                if trimmed_error + 5 < error:
                    error, letter = trimmed_error + 5, alternative
            if error < 80 and (end not in best or cost + error < best[end][0]):
                best[end] = cost + error, prefix + letter
    cost, word = best.get(width, (0, ""))
    return word if len(word) >= 2 and cost < 55 * len(word) else ""


def read_password_image(url, user_agent):
    # Only the observed public image service. Never forward the forum session.
    try:
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "i.ibb.co"
            or not parsed.path.lower().endswith(".png")
        ):
            return ""
        with requests.get(
            url,
            headers={"User-Agent": user_agent},
            timeout=DOWNLOAD_REQUEST_TIMEOUT_SECONDS,
            stream=True,
            allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                return ""
            data = bytearray()
            for chunk in response.iter_content(16384):
                data.extend(chunk)
                if len(data) > _MAX_BYTES:
                    return ""
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            if image.width <= 1024 and image.height <= 256:
                return recognize(image)
    except (
        requests.RequestException,
        OSError,
        ValueError,
        Image.DecompressionBombError,
    ):
        pass
    return ""
