"""Private, generated assets. Only the metadata header contains runtime settings."""

import json
from functools import cache
from pathlib import Path

_DIRECTORY = Path(__file__).with_name("userscripts")
SCRIPTS = {
    "al": ("al",),
    "filecrypt": (),
    "he": ("he",),
    "hide": (),
    "junkies": ("sj", "dj"),
    "keeplinks": (),
    "tolink": (),
}


@cache
def _read(name):
    content = (_DIRECTORY / f"{name}.user.js").read_text(encoding="utf-8")
    header, marker, body = content.partition("// ==/UserScript==")
    if not marker:
        raise ValueError(f"Missing metadata in {name}")
    return header + marker, body


@cache
def _localization():
    messages = json.loads((_DIRECTORY / "ui.json").read_text(encoding="utf-8"))
    runtime = (_DIRECTORY / "ui.js").read_text(encoding="utf-8")
    return f"const quasarrUserscriptMessages = {json.dumps(messages)};\n{runtime}"


def render_userscript(name, metadata):
    header, body = _read(name)
    if metadata:
        header = header.format(**metadata)
    return f"{header}\n(() => {{\n{_localization()}\n{body}\n}})();\n"
