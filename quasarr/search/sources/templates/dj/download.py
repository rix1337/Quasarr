# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from quasarr.downloads.sources.helpers.abstract_source import AbstractDownloadSource
from quasarr.downloads.sources.helpers.junkies import _release_matches_requested_mirrors
from quasarr.i18n import translate
from quasarr.providers.hostname_issues import mark_hostname_issue
from quasarr.providers.log import info


class Source(AbstractDownloadSource):
    initials = "dj"

    def get_download_links(self, shared_state, url, mirrors, title, password):
        """
        DJ source handler - the site itself acts as a protected crypter.
        Returns the URL for CAPTCHA solving via userscript.
        """
        try:
            if not _release_matches_requested_mirrors(
                url, mirrors, shared_state.values["user_agent"], title
            ):
                info(
                    translate(
                        "No requested mirrors are available for {title}", title=title
                    )
                )
                return {"links": []}
        except Exception as e:
            info(translate("Error checking mirrors for {title}: {e}", title=title, e=e))
            mark_hostname_issue(
                Source.initials,
                "download",
                e,
            )
            return {"links": []}

        return {"links": [[url, "junkies"]]}
