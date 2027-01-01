# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

"""BX as a bundled template whose code steps live in the modules beside it.

BX is a logged-in XenForo forum serving Movies, Audio, TV, and Magazines.
"""

TEMPLATE = {
    "name": "BX",
    "language": "de",
    "categories": [2000, 3000, 5000, 7000],
    "urls": {
        "forum_movies_4k": "https://{host}/forum/4k-uhd.156/?order=post_date&direction=desc",
        "forum_movies_hd": "https://{host}/forum/hd-area.146/?order=post_date&direction=desc",
        "forum_movies_anim": "https://{host}/forum/animationsfilm-zeichentrick.148/?order=post_date&direction=desc",
        "forum_movies_sd": "https://{host}/forum/filme.144/?order=post_date&direction=desc",
        "forum_movies_doku": "https://{host}/forum/dokumentationen.150/?order=post_date&direction=desc",
        "forum_movies_dvd": "https://{host}/forum/dvd-area.145/?order=post_date&direction=desc",
        "forum_shows": "https://{host}/forum/serien.147/?order=post_date&direction=desc",
        "forum_shows_anim": "https://{host}/forum/animationsfilm-zeichentrick.148/?order=post_date&direction=desc",
        "forum_shows_doku": "https://{host}/forum/dokumentationen.150/?order=post_date&direction=desc",
        "forum_music": "https://{host}/forum/biete-musik.137/?order=post_date&direction=desc",
        "forum_music_lossless": "https://{host}/forum/lossless.138/?order=post_date&direction=desc",
        "forum_audiobooks": "https://{host}/forum/h%C3%B6rb%C3%BCcher-und-h%C3%B6rspiele.140/?order=post_date&direction=desc",
        "forum_books": "https://{host}/forum/magazine-und-zeitschriften.130/?order=post_date&direction=desc",
        "forum_books_dauerangebote": "https://{host}/forum/magazine-und-literatur-dauerangebote.129/?order=post_date&direction=desc",
        "search": "https://{host}/search/search",
        "search_results": "https://{host}/search/{search_id}/",
    },
    "capabilities": {
        "supports_imdb": True,
        "supports_phrase": True,
        "supports_absolute_numbering": False,
        "supports_date_numbering": False,
        "requires_login": True,
        "requires_account": True,
        "invite_only": False,
        "requires_browser_solver": False,
    },
    "hooks": {"feed": "search", "search": "search", "download": "download"},
}
