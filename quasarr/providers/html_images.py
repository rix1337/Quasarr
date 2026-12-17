# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

favicon = "/static/images/favicon.webp"
logo = "/static/images/logo.webp"
browser_check = "/static/images/browser_check.webp"
jdownloader = "/static/images/jdownloader.webp"
discord = "/static/images/discord.webp"
telegram = "/static/images/telegram.webp"
pushover = "/static/images/pushover.webp"
notifications = "/static/images/notifications.svg"

# Language flag emoji shown in the hostname editor. Windows lacks regional-
# indicator flag glyphs, so the editor swaps these for the inline SVGs below.
LANGUAGE_FLAG_EMOJI = {
    "en": "\U0001f1ec\U0001f1e7",  # 🇬🇧
    "de": "\U0001f1e9\U0001f1ea",  # 🇩🇪
    "fr": "\U0001f1eb\U0001f1f7",  # 🇫🇷
}

# Wavy 60x42 flag SVGs (gloss + waving outline) used as the Windows fallback for
# the language emoji above. Keyed by the same two-letter language code.
FLAG_SVGS = {
    "en": '<svg viewBox="0 0 60 42" class="lang-flag-svg"><defs><clipPath id="flag-en-wave"><path d="M0,3 Q15,0 30,3 T60,3 L60,39 Q45,42 30,39 T0,39 Z"/></clipPath><clipPath id="flag-en-diag"><path d="M30,21 h30 v21 z v21 h-30 z h-30 v-21 z v-21 h30 z"/></clipPath><linearGradient id="flag-en-gloss" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#fff" stop-opacity="0.4"/><stop offset="50%" stop-color="#fff" stop-opacity="0.1"/><stop offset="100%" stop-color="#000" stop-opacity="0.15"/></linearGradient></defs><g clip-path="url(#flag-en-wave)"><rect fill="#012169" width="60" height="42"/><path d="M0,0 L60,42 M60,0 L0,42" stroke="#fff" stroke-width="7"/><path d="M0,0 L60,42 M60,0 L0,42" stroke="#C8102E" stroke-width="4" clip-path="url(#flag-en-diag)"/><path d="M30,0 v42 M0,21 h60" stroke="#fff" stroke-width="12"/><path d="M30,0 v42 M0,21 h60" stroke="#C8102E" stroke-width="7"/><rect fill="url(#flag-en-gloss)" width="60" height="42"/></g></svg>',
    "de": '<svg viewBox="0 0 60 42" class="lang-flag-svg"><defs><clipPath id="flag-de-wave"><path d="M0,3 Q15,0 30,3 T60,3 L60,39 Q45,42 30,39 T0,39 Z"/></clipPath><linearGradient id="flag-de-gloss" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#fff" stop-opacity="0.4"/><stop offset="50%" stop-color="#fff" stop-opacity="0.1"/><stop offset="100%" stop-color="#000" stop-opacity="0.15"/></linearGradient></defs><g clip-path="url(#flag-de-wave)"><path fill="#000" d="M0,3 Q15,0 30,3 T60,3 L60,15 Q45,18 30,15 T0,15 Z"/><path fill="#D00" d="M0,15 Q15,12 30,15 T60,15 L60,27 Q45,30 30,27 T0,27 Z"/><path fill="#FFCE00" d="M0,27 Q15,24 30,27 T60,27 L60,39 Q45,42 30,39 T0,39 Z"/><rect fill="url(#flag-de-gloss)" width="60" height="42"/></g></svg>',
    "fr": '<svg viewBox="0 0 60 42" class="lang-flag-svg"><defs><clipPath id="flag-fr-wave"><path d="M0,3 Q15,0 30,3 T60,3 L60,39 Q45,42 30,39 T0,39 Z"/></clipPath><linearGradient id="flag-fr-gloss" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#fff" stop-opacity="0.4"/><stop offset="50%" stop-color="#fff" stop-opacity="0.1"/><stop offset="100%" stop-color="#000" stop-opacity="0.15"/></linearGradient></defs><g clip-path="url(#flag-fr-wave)"><rect fill="#0055A4" width="20" height="42" x="0"/><rect fill="#fff" width="20" height="42" x="20"/><rect fill="#EF4135" width="20" height="42" x="40"/><rect fill="url(#flag-fr-gloss)" width="60" height="42"/></g></svg>',
}
