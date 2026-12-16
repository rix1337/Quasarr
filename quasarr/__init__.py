# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import multiprocessing
import os
import sys
import tempfile
import time

from dotenv import load_dotenv

from quasarr.api import get_api
from quasarr.constants import FALLBACK_USER_AGENT
from quasarr.i18n import LogMessage, translate
from quasarr.providers import auth, shared_state, version, web_server
from quasarr.providers.hostname_issues import (
    clear_all_hostname_issues,
    record_configured_hostnames,
)
from quasarr.providers.log import (
    configure_error_log,
    crit,
    debug,
    error,
    get_log_level,
    info,
    log_level_names,
    warn,
)
from quasarr.providers.notifications import send_notification
from quasarr.providers.notifications.helpers.notification_types import NotificationType
from quasarr.providers.statistics import StatsHelper
from quasarr.providers.utils import (
    Unbuffered,
    check_flaresolverr,
    check_ip,
    extract_allowed_keys,
    validate_address,
)
from quasarr.search.sources.helpers import (
    get_login_required_hostnames,
    get_radarr_required_hostnames,
    get_sonarr_required_hostnames,
)
from quasarr.storage.config import Config, get_clean_hostnames
from quasarr.storage.custom_sources import get_custom_sources
from quasarr.storage.setup import (
    flaresolverr_config,
    hostname_credentials_config,
    hostnames_config,
    initialize_crypter_settings,
    initialize_notification_settings,
    initialize_radarr_client,
    initialize_sonarr_client,
    initialize_timeout_slow_mode_settings,
    is_radarr_configured,
    is_radarr_skipped,
    is_sonarr_configured,
    is_sonarr_skipped,
    jdownloader_config,
    path_config,
    radarr_config,
    recover_api_key,
    select_arr_client_config,
    sonarr_config,
    split_arr_required_sites,
)
from quasarr.storage.sqlite_database import DataBase

load_dotenv(override=True)


def run():
    # Start the worker processes the same way on every platform. "fork" hands
    # children a copy of the parent's memory, including objects bound to the
    # parent process (file locks, open handles), and Python deprecates forking a
    # multi-threaded process. macOS and Python 3.14 already default to "spawn";
    # pinning it keeps Docker on the same, safer path instead of drifting with
    # the interpreter default. Children re-import from the installed package, so
    # a slow /config volume does not affect worker startup.
    multiprocessing.set_start_method("spawn", force=True)

    with multiprocessing.Manager() as manager, web_server.web_runtime():
        shared_state_dict = manager.dict()
        shared_state_lock = manager.Lock()
        shared_state.set_state(shared_state_dict, shared_state_lock)

        sys.stdout = Unbuffered(sys.stdout)

        print(
            translate(
                "┌────────────────────────────────────┐\n  Quasarr {version} by RiX\n  {url}\n└────────────────────────────────────┘",
                version=version.get_version(),
                url="https://github.com/rix1337/Quasarr",
            )
        )

        print(translate("\n===== Recommended Services ====="))
        print(
            translate(
                '👉 Fast premium downloads: "{url}" 👈',
                url="https://linksnappy.com/?ref=397097",
            )
        )
        print(
            translate(
                '👉 Fallback multihoster: "{url}" 👈',
                url="https://debrid-link.com/id/EuXk5",
            )
        )
        print(
            translate(
                '👉 Automated CAPTCHA solutions: "{url}" 👈',
                url="https://github.com/rix1337/Quasarr?tab=readme-ov-file#quasarrcompanion",
            )
        )

        port = int(os.environ.get("PORT", "8080"))
        internal_address_env = os.environ.get("INTERNAL_ADDRESS")
        external_address_env = os.environ.get("EXTERNAL_ADDRESS")

        config_path = ""
        if os.environ.get("DOCKER"):
            config_path = "/config"
            if not internal_address_env:
                error(
                    translate(
                        "You must set the INTERNAL_ADDRESS variable to a locally reachable URL, e.g. {url} The local URL will be used by Radarr/Sonarr to connect to Quasarr Stopping Quasarr...",
                        url="http://192.168.1.1:8080",
                    )
                )
                sys.exit(1)
            internal_address = internal_address_env
        else:
            if internal_address_env:
                internal_address = internal_address_env
            else:
                internal_address = f"http://{check_ip()}:{port}"

        if external_address_env:
            external_address = external_address_env
        else:
            external_address = internal_address

        validate_address(internal_address, "INTERNAL_ADDRESS")
        validate_address(external_address, "EXTERNAL_ADDRESS")

        shared_state.set_connection_info(internal_address, external_address, port)

        if not config_path:
            config_path_file = "Quasarr.conf"
            if not os.path.exists(config_path_file):
                path_config(shared_state)
            with open(config_path_file, "r") as f:
                config_path = f.readline().strip()

        os.makedirs(config_path, exist_ok=True)

        try:
            temp_file = tempfile.TemporaryFile(dir=config_path)
            temp_file.close()
        except Exception as e:
            error(
                translate(
                    'Could not access "{config_path}": {e}"Stopping Quasarr...',
                    config_path=config_path,
                    e=e,
                )
            )
            sys.exit(1)

        configure_error_log(config_path)
        shared_state.set_files(config_path)
        shared_state.update("started_at", time.time())
        if DataBase.maintain(shared_state.values["dbfile"]) is False:
            error(
                translate(
                    "Stopping Quasarr because Quasarr.db failed its integrity check."
                )
            )
            sys.exit(1)
        Config.prune_unsupported_keys(shared_state.values["configfile"])
        shared_state.update("config", Config)
        shared_state.update("database", DataBase)
        auth.initialize_browser_actions()
        # The first Sites page already uses the authenticated API.
        api = Config("API")
        if not api.has_stored_value("key"):
            shared_state.generate_api_key()
        elif not api.get("key"):
            recover_api_key(shared_state)
        StatsHelper(shared_state).prune()
        supported_hostnames = extract_allowed_keys(Config._DEFAULT_CONFIG, "Hostnames")
        shared_state.update("sites", [key.upper() for key in supported_hostnames])
        # Set fallback user agent immediately so it's available while background check runs
        shared_state.update("user_agent", FALLBACK_USER_AGENT)
        shared_state.update("helper_active", False)

        cleared_hostname_issues = clear_all_hostname_issues()
        if cleared_hostname_issues:
            info(
                translate(
                    "Cleared {cleared_hostname_issues} stale hostname issues on startup",
                    cleared_hostname_issues=cleared_hostname_issues,
                )
                if cleared_hostname_issues != 1
                else translate(
                    "Cleared {cleared_hostname_issues} stale hostname issue on startup",
                    cleared_hostname_issues=cleared_hostname_issues,
                )
            )

        hostnames = get_clean_hostnames(shared_state)
        if not hostnames and not get_custom_sources():
            hostnames_config(shared_state)
            hostnames = get_clean_hostnames(shared_state)

        record_configured_hostnames()

        # Check credentials for login-required hostnames
        skip_login_db = DataBase("skip_login")

        for site in get_login_required_hostnames():
            hostname = Config("Hostnames").get(site)
            if hostname:
                # dj and sj share the same credentials under JUNKIES
                section = "JUNKIES" if site in ["dj", "sj"] else site.upper()
                site_config = Config(section)
                user = site_config.get("user")
                password = site_config.get("password")
                if not user or not password:
                    skip_val = skip_login_db.retrieve(site)
                    if skip_val and str(skip_val).lower() == "true":
                        info(
                            translate(
                                '"{site}" login skipped by user preference',
                                site=site.upper(),
                            )
                        )
                    else:
                        info(
                            translate(
                                '"{site}" credentials missing. Launching setup...',
                                site=site.upper(),
                            )
                        )
                        hostname_credentials_config(
                            shared_state, site.upper(), hostname
                        )

        # Check FlareSolverr configuration
        skip_flaresolverr_db = DataBase("skip_flaresolverr")
        flaresolverr_skipped = skip_flaresolverr_db.retrieve("skipped")
        flaresolverr_url = Config("FlareSolverr").get("url")

        if not flaresolverr_url and not flaresolverr_skipped:
            flaresolverr_config(shared_state)

        # Configure one *arr client if configured hostnames need movie or TV search.
        initialize_radarr_client(shared_state)
        initialize_sonarr_client(shared_state)
        radarr_required_sites = [
            site
            for site in get_radarr_required_hostnames()
            if Config("Hostnames").get(site)
        ]
        sonarr_required_sites = [
            site
            for site in get_sonarr_required_hostnames()
            if Config("Hostnames").get(site)
        ]
        radarr_skipped = is_radarr_skipped()
        sonarr_skipped = is_sonarr_skipped()
        if radarr_skipped and radarr_required_sites:
            warn(translate("Radarr setup was skipped; movie search is unavailable."))
        if sonarr_skipped and sonarr_required_sites:
            warn(translate("Sonarr setup was skipped; TV search is unavailable."))
        if (
            radarr_skipped
            and sonarr_skipped
            and (radarr_required_sites or sonarr_required_sites)
        ):
            error(
                translate(
                    "Both Radarr and Sonarr setup were skipped. Configure one to continue."
                )
            )
            radarr_skipped = False
            sonarr_skipped = False

        (
            radarr_only_sites,
            sonarr_only_sites,
            dual_category_sites,
        ) = split_arr_required_sites(radarr_required_sites, sonarr_required_sites)

        if (
            radarr_only_sites
            and not is_radarr_configured(shared_state)
            and not radarr_skipped
        ):
            radarr_config(shared_state, sorted(radarr_only_sites))
            initialize_radarr_client(shared_state)
        if (
            sonarr_only_sites
            and not is_sonarr_configured(shared_state)
            and not sonarr_skipped
        ):
            sonarr_config(shared_state, sorted(sonarr_only_sites))
            initialize_sonarr_client(shared_state)

        if (
            dual_category_sites
            and not is_radarr_configured(shared_state)
            and not is_sonarr_configured(shared_state)
        ):
            if radarr_skipped:
                sonarr_config(shared_state, sorted(dual_category_sites))
                initialize_sonarr_client(shared_state)
            elif sonarr_skipped:
                radarr_config(shared_state, sorted(dual_category_sites))
                initialize_radarr_client(shared_state)
            else:
                client = select_arr_client_config(
                    shared_state,
                    sorted(dual_category_sites),
                    sorted(dual_category_sites),
                )
                if client == "radarr":
                    radarr_config(shared_state, sorted(dual_category_sites))
                    initialize_radarr_client(shared_state)
                elif client == "sonarr":
                    sonarr_config(shared_state, sorted(dual_category_sites))
                    initialize_sonarr_client(shared_state)

        config = Config("JDownloader")
        user = config.get("user")
        password = config.get("password")
        device = config.get("device")

        if not user or not password or not device:
            jdownloader_config(shared_state)

        initialize_notification_settings(shared_state)
        initialize_timeout_slow_mode_settings(shared_state)
        initialize_crypter_settings(shared_state)

        print(
            translate(
                "\n===== Quasarr {log_level_names} Log =====",
                log_level_names=log_level_names[get_log_level()],
            )
        )

        # Start Logging
        info(
            translate(
                "Web UI: <blue>{external_address}</blue>",
                external_address=shared_state.values["external_address"],
            )
        )
        debug(translate('Config path: "{config_path}"', config_path=config_path))

        # Hostnames log
        hostnames_log = []
        set_hostnames_count = 0
        for key in supported_hostnames:
            if key in hostnames:
                hostnames_log.append(
                    f"<bg green><black>{key.upper()}</black></bg green>"
                )
                set_hostnames_count += 1
            else:
                hostnames_log.append(
                    f"<bg black><white>{key.upper()}</white></bg black>"
                )

        total_hostnames_count = len(supported_hostnames)
        if set_hostnames_count == total_hostnames_count:
            count_str = f"<g>{set_hostnames_count}</g>/<g>{total_hostnames_count}</g>"
        else:
            count_str = f"<y>{set_hostnames_count}</y>/<g>{total_hostnames_count}</g>"

        info(
            translate(
                "Hostnames: [{hostnames_log}] {count_str} set",
                hostnames_log=" ".join(hostnames_log),
                count_str=count_str,
            )
        )
        own_sites = get_custom_sources()
        if own_sites:
            info(
                translate(
                    "Your own sites: [{value}]",
                    value=" ".join((k.upper() for k in sorted(own_sites))),
                )
            )
        from quasarr.search.sources.templates import get_templates, is_modified

        changed = [k.upper() for k in sorted(get_templates()) if is_modified(k)]
        if changed:
            warn(
                translate(
                    "Changed by you: [{changed}]. Issues about changed sites are not supported; reset them under Sites before reporting a problem.",
                    changed=" ".join(changed),
                )
            )

        protected = shared_state.get_db("protected").retrieve_all_titles()
        if protected:
            package_count = len(protected)
            info(
                translate(
                    'CAPTCHA-Solution required for <y>{package_count}</y> packages at: "{external_address}/captcha"!',
                    package_count=package_count,
                    external_address=shared_state.values["external_address"],
                )
                if package_count > 1
                else translate(
                    'CAPTCHA-Solution required for <y>{package_count}</y> package at: "{external_address}/captcha"!',
                    package_count=package_count,
                    external_address=shared_state.values["external_address"],
                )
            )

        flaresolverr = multiprocessing.Process(
            target=flaresolverr_checker,
            args=(shared_state_dict, shared_state_lock),
            daemon=True,
        )
        flaresolverr.start()

        jdownloader = multiprocessing.Process(
            target=jdownloader_connection,
            args=(shared_state_dict, shared_state_lock),
            daemon=True,
        )
        jdownloader.start()

        updater = multiprocessing.Process(
            target=update_checker,
            args=(shared_state_dict, shared_state_lock),
            daemon=True,
        )
        updater.start()

        try:
            get_api(shared_state_dict, shared_state_lock)
        except KeyboardInterrupt:
            sys.exit(0)


def flaresolverr_checker(shared_state_dict, shared_state_lock):
    try:
        shared_state.set_state(shared_state_dict, shared_state_lock)
        configure_error_log(os.path.dirname(shared_state.values["configfile"]))

        # Check if FlareSolverr was previously skipped
        skip_flaresolverr_db = DataBase("skip_flaresolverr")
        flaresolverr_skipped = skip_flaresolverr_db.retrieve("skipped")

        flaresolverr_url = Config("FlareSolverr").get("url")

        # If FlareSolverr is not configured and not skipped, it means it's the first run
        # and the user needs to be prompted via the WebUI.
        # This background process should NOT block or prompt the user.
        # It should only check and log the status.
        if not flaresolverr_url and not flaresolverr_skipped:
            info(
                translate(
                    "FlareSolverr URL not configured. Please configure it via the WebUI."
                )
            )
            info(translate("Some sites (AL) will not work without FlareSolverr."))
            return  # Exit the checker, it will be re-checked if user configures it later

        if flaresolverr_skipped:
            info(translate("FlareSolverr setup skipped by user preference"))
            info(
                translate(
                    "Some sites (AL) will not work without FlareSolverr. Configure it later in the web UI."
                )
            )
        elif flaresolverr_url:
            debug(
                translate(
                    "Checking FlareSolverr at URL: <blue>{flaresolverr_url}</blue>",
                    flaresolverr_url=flaresolverr_url,
                )
            )
            flaresolverr_version_checked = check_flaresolverr(
                shared_state, flaresolverr_url
            )
            if flaresolverr_version_checked:
                info(
                    translate(
                        "FlareSolverr connection successful: <g>v.{flaresolverr_version_checked}</g>",
                        flaresolverr_version_checked=flaresolverr_version_checked,
                    )
                )
                debug(
                    translate(
                        "Using Flaresolverr's User-Agent: <g>{user_agent}</g>",
                        user_agent=shared_state.values["user_agent"],
                    )
                )
            else:
                warn(translate("FlareSolverr check failed - using fallback user agent"))
                # Fallback user agent is already set in main process, but we log it
                info(
                    translate(
                        'User Agent (fallback): "{fallback_user_agent}"',
                        fallback_user_agent=FALLBACK_USER_AGENT,
                    )
                )

    except KeyboardInterrupt:
        pass
    except Exception as e:
        error(
            translate("An unexpected error occurred in FlareSolverr checker: {e}", e=e)
        )


def update_checker(shared_state_dict, shared_state_lock):
    try:
        shared_state.set_state(shared_state_dict, shared_state_lock)
        configure_error_log(os.path.dirname(shared_state.values["configfile"]))

        message = LogMessage("!!! UPDATE AVAILABLE !!!")
        link = "https://github.com/rix1337/Quasarr/releases/latest"

        shared_state.update("last_checked_version", f"v.{version.get_version()}")

        while True:
            try:
                update_available = version.newer_version_available()
            except Exception as e:
                error(
                    translate(
                        "Error getting latest version: {e}!\nPlease manually check: <blue>{link}</blue> for more information!",
                        e=e,
                        link=link,
                    )
                )
                update_available = None

            if (
                update_available
                and shared_state.values["last_checked_version"] != update_available
            ):
                shared_state.update("last_checked_version", update_available)
                info(message.localized)
                info(
                    translate(
                        "Please update to {update_available} as soon as possible!",
                        update_available=update_available,
                    )
                )
                info(translate('Release notes at: "{link}"', link=link))
                update_available = {"version": update_available, "link": link}
                send_notification(
                    shared_state,
                    str(message),
                    NotificationType.QUASARR_UPDATE,
                    details=update_available,
                )

            # wait one hour before next check
            time.sleep(60 * 60)
    except KeyboardInterrupt:
        pass


def jdownloader_connection(shared_state_dict, shared_state_lock):
    try:
        shared_state.set_state(shared_state_dict, shared_state_lock)
        configure_error_log(os.path.dirname(shared_state.values["configfile"]))

        while True:
            shared_state.set_device_from_config()

            device = shared_state.get_device()

            try:
                info(
                    translate(
                        "Connection to JDownloader successful: <g>{name}</g>",
                        name=device.name,
                    )
                )
            except Exception as e:
                crit(
                    translate(
                        "Error connecting to JDownloader: {e}! Stopping Quasarr...", e=e
                    )
                )
                sys.exit(1)

            try:
                shared_state.set_device_settings()
            except Exception as e:
                error(translate("Error checking settings: {e}", e=e))

            try:
                shared_state.update_jdownloader()
            except Exception as e:
                error(translate("Error updating JDownloader: {e}", e=e))

            try:
                shared_state.start_downloads()
            except Exception as e:
                error(translate("Error starting downloads: {e}", e=e))

            while True:
                time.sleep(300)
                device_state = shared_state.check_device(
                    shared_state.values.get("device")
                )
                if not device_state:
                    warn(translate("Lost connection to JDownloader. Reconnecting..."))
                    shared_state.update("device", False)
                    break

    except KeyboardInterrupt:
        pass
