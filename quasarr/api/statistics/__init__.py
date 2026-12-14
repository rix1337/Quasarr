# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import os

from bottle import redirect

from quasarr.providers.error_report import read_site_errors, site_error_issue_url
from quasarr.providers.statistics import StatsHelper
from quasarr.providers.version import get_version
from quasarr.web.statistics import no_site_errors, render_statistics


def setup_statistics(app, shared_state):
    @app.get("/statistics")
    def statistics():
        history = StatsHelper(shared_state).get_history()
        errors = read_site_errors(os.path.dirname(shared_state.values["configfile"]))
        return render_statistics(history, bool(errors))

    @app.get("/statistics/report-site-errors")
    def report_site_errors():
        configfile = shared_state.values["configfile"]
        url = site_error_issue_url(
            os.path.dirname(configfile),
            _configured_hostnames(shared_state),
            configfile,
        )
        if url:
            redirect(url)
        return no_site_errors(get_version())


def _configured_hostnames(shared_state):
    from quasarr.search.sources.helpers import get_hostnames
    from quasarr.storage.custom_sources import get_custom_sources

    config = shared_state.values["config"]("Hostnames")
    hostnames = {key: config.get(key) for key in get_hostnames()}
    hostnames.update(
        {key: source.hostname for key, source in get_custom_sources().items()}
    )
    return {key: host for key, host in hostnames.items() if host}
