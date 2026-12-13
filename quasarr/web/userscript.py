"""Private, generated assets. Only the metadata header contains runtime settings."""

from functools import cache
from pathlib import Path

from quasarr.providers import shared_state

_DIRECTORY = Path(__file__).with_name("userscripts")
SCRIPTS = {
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


def render_userscript(name):
    fields = SCRIPTS[name]
    header, body = _read(name)
    if fields:
        config = shared_state.values["config"]("Hostnames")
        header = header.format(**{key: config.get(key) for key in fields})
    return header + body
