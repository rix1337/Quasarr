"""Language for local console output and log files, independent of browser settings."""

import json
import os
from functools import lru_cache
from importlib.resources import files

# English covers all remaining zones, including Australia and the English-speaking Americas.
_ZONES = {
    "de": """
        Europe/Berlin Europe/Busingen Europe/Vaduz Europe/Vienna Europe/Zurich
    """,
    "fr": """
        Europe/Paris Europe/Brussels Europe/Luxembourg Europe/Monaco
        America/Montreal America/Port-au-Prince America/Martinique America/Guadeloupe
        America/Marigot America/St_Barthelemy America/Miquelon America/Cayenne
        Africa/Abidjan Africa/Algiers Africa/Bamako Africa/Bangui Africa/Brazzaville
        Africa/Bujumbura Africa/Conakry Africa/Dakar Africa/Douala Africa/Kinshasa
        Africa/Libreville Africa/Lome Africa/Lubumbashi Africa/Ndjamena Africa/Niamey
        Africa/Ouagadougou Africa/Porto-Novo Indian/Mayotte Indian/Reunion
        Pacific/Noumea Pacific/Tahiti Pacific/Marquesas Pacific/Gambier Pacific/Wallis
    """,
    "es": """
        Europe/Madrid Atlantic/Canary Africa/Ceuta Africa/Malabo
        America/Argentina/Buenos_Aires America/Argentina/Catamarca
        America/Argentina/ComodRivadavia America/Argentina/Cordoba America/Argentina/Jujuy
        America/Argentina/La_Rioja America/Argentina/Mendoza America/Argentina/Rio_Gallegos
        America/Argentina/Salta America/Argentina/San_Juan America/Argentina/San_Luis
        America/Argentina/Tucuman America/Argentina/Ushuaia America/Buenos_Aires
        America/Catamarca America/Cordoba America/Jujuy America/Mendoza America/Rosario
        America/Asuncion America/Bahia_Banderas America/Bogota America/Cancun
        America/Caracas America/Chihuahua America/Ciudad_Juarez America/Costa_Rica
        America/Coyhaique America/El_Salvador America/Ensenada America/Guatemala
        America/Guayaquil America/Havana America/Hermosillo America/La_Paz America/Lima
        America/Managua America/Matamoros America/Mazatlan America/Merida America/Mexico_City
        America/Monterrey America/Montevideo America/Ojinaga America/Panama America/Puerto_Rico
        America/Punta_Arenas America/Santa_Isabel America/Santiago America/Santo_Domingo
        America/Tegucigalpa America/Tijuana Pacific/Easter Pacific/Galapagos
        Chile/Continental Chile/EasterIsland Cuba Mexico/BajaNorte Mexico/BajaSur Mexico/General
    """,
    "zh": """
        Asia/Shanghai Asia/Urumqi Asia/Chongqing Asia/Chungking Asia/Harbin
        Asia/Kashgar Asia/Hong_Kong Asia/Macau Asia/Macao Asia/Taipei Hongkong PRC ROC
    """,
    "ru": """
        Europe/Kaliningrad Europe/Moscow Europe/Kirov Europe/Volgograd Europe/Astrakhan
        Europe/Saratov Europe/Ulyanovsk Europe/Samara W-SU
        Asia/Yekaterinburg Asia/Omsk Asia/Novosibirsk Asia/Barnaul Asia/Tomsk
        Asia/Novokuznetsk Asia/Krasnoyarsk Asia/Irkutsk Asia/Chita Asia/Yakutsk
        Asia/Khandyga Asia/Vladivostok Asia/Ust-Nera Asia/Magadan Asia/Sakhalin
        Asia/Srednekolymsk Asia/Kamchatka Asia/Anadyr
    """,
    "pt": """
        Europe/Lisbon Portugal Atlantic/Madeira Atlantic/Azores Atlantic/Cape_Verde
        Africa/Luanda Africa/Bissau Africa/Maputo Africa/Sao_Tome Asia/Dili
        America/Noronha America/Belem America/Fortaleza America/Recife America/Araguaina
        America/Maceio America/Bahia America/Sao_Paulo America/Campo_Grande America/Cuiaba
        America/Santarem America/Porto_Velho America/Boa_Vista America/Manaus
        America/Eirunepe America/Rio_Branco America/Porto_Acre
        Brazil/Acre Brazil/DeNoronha Brazil/East Brazil/West
    """,
    "it": "Europe/Rome Europe/San_Marino Europe/Vatican",
    "uk": """
        Europe/Kyiv Europe/Kiev Europe/Uzhgorod Europe/Zaporozhye Europe/Simferopol
    """,
}
LANGUAGES = tuple(_ZONES)
_ZONE_LANGUAGE = {
    zone.casefold(): code for code, zones in _ZONES.items() for zone in zones.split()
}


def resolve_language(override: str | None, tz: str | None) -> str:
    code = (override or "").strip().lower()
    if code and code != "auto":
        code = code.replace("_", "-").split("-")[0]
        return code if code in _ZONES else "en"
    zone = (tz or "").strip().removeprefix(":").casefold()
    # TZ may also point at a zoneinfo file, including the posix and right trees.
    zone = (
        zone.rsplit("/zoneinfo/", 1)[-1].removeprefix("posix/").removeprefix("right/")
    )
    return _ZONE_LANGUAGE.get(zone, "en")


@lru_cache(maxsize=1)
def _catalog() -> dict[str, str]:
    code = resolve_language(os.getenv("QUASARR_LANGUAGE"), os.getenv("TZ"))
    if code != "en":
        try:
            data = json.loads(
                files(__package__).joinpath(f"{code}.json").read_text(encoding="utf-8")
            )
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return {}


def translate(message: str, /, **values) -> str:
    """Render a console message. Leave Loguru's own placeholders for its formatter."""
    translated = _catalog().get(message)
    if isinstance(translated, str) and translated:
        try:
            return translated.format(**values) if values else translated
        except (KeyError, IndexError, ValueError, AttributeError):
            pass
    return message.format(**values) if values else message


class LogMessage(str):
    """A message shared by an English API or database field and the local log."""

    localized: str

    def __new__(cls, message: str, /, **values):
        original = message.format(**values) if values else message
        result = super().__new__(cls, original)
        result.localized = translate(message, **values)
        return result
