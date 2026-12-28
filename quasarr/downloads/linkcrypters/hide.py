# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from urllib.parse import parse_qs, urlsplit

from quasarr.constants import PROTECTED_PATTERNS


class HideEpisodeError(Exception):
    """An episode grab must never fall back to an unfiltered container."""


def is_hide_link(link):
    url = link[0] if isinstance(link, (list, tuple)) and link else link
    return isinstance(url, str) and bool(PROTECTED_PATTERNS["hide"].search(url))


def hide_links_first(links):
    """Open Hide before other crypters of the same release: it asks for no CAPTCHA."""
    return sorted(links, key=lambda link: not is_hide_link(link))


def _episode_selection(url):
    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    if "season" not in query and "episode" not in query:
        return None
    try:
        if len(query["season"]) != 1 or len(query["episode"]) != 1:
            raise ValueError
        season = int(query["season"][0])
        episode = int(query["episode"][0])
        if season < 0 or episode <= 0:
            raise ValueError
    except (KeyError, ValueError):
        raise HideEpisodeError("Invalid Hide episode selection") from None
    return season, episode


def confirm_hide_episode_selection(links, confirmation):
    """Require browser/helper confirmation for an explicitly selected Hide grab."""
    selections = []
    for link in links or []:
        url = link[0] if isinstance(link, (list, tuple)) else link
        if isinstance(url, str) and urlsplit(url).hostname in (
            "hide.cx",
            "www.hide.cx",
        ):
            selections.append(_episode_selection(url))
    expected = [selection for selection in selections if selection is not None]
    if not expected:
        return
    if len(set(selections)) != 1:
        raise HideEpisodeError("Inconsistent Hide episode selection")
    try:
        if not isinstance(confirmation, dict) or any(
            isinstance(confirmation.get(key), (bool, float))
            for key in ("season", "episode")
        ):
            raise ValueError
        actual = (int(confirmation["season"]), int(confirmation["episode"]))
    except (KeyError, TypeError, ValueError):
        raise HideEpisodeError("Hide episode selection was not confirmed") from None
    if actual != expected[0]:
        raise HideEpisodeError("Hide episode selection was not confirmed")
    return expected[0]
