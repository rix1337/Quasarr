# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import os
import sys

from bottle import Bottle, request

from quasarr.i18n import translate
from quasarr.providers import web_server
from quasarr.providers.log import info
from quasarr.storage.setup.common import (
    add_no_cache_headers,
    render_reconnect_success,
    setup_auth,
)
from quasarr.web.setup import config_path_page


def path_config(shared_state):
    app = Bottle()
    add_no_cache_headers(app)
    setup_auth(app)

    current_path = os.path.dirname(os.path.abspath(sys.argv[0]))

    @app.get("/")
    def config_form():
        return config_path_page(current_path)

    def set_config_path(config_path):
        config_path_file = "Quasarr.conf"

        if not config_path:
            config_path = current_path

        config_path = config_path.replace("\\", "/")
        config_path = config_path[:-1] if config_path.endswith("/") else config_path

        if not os.path.exists(config_path):
            os.makedirs(config_path)

        with open(config_path_file, "w") as f:
            f.write(config_path)

        return config_path

    @app.post("/api/config")
    def set_config():
        config_path = request.forms.get("config_path")
        config_path = set_config_path(config_path)
        web_server.finish_setup_step()
        return render_reconnect_success(f'Config path set to: "{config_path}"')

    info(
        translate(
            'Starting web server for config at: "{external_address}".',
            external_address=shared_state.values["external_address"],
        )
    )
    info(translate("Please set desired config path there!"))
    return web_server.serve_setup(app)
