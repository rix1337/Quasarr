# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

from bottle import redirect, request

from quasarr.downloads.backends import (
    mixed_mode,
    pyload,
    removal_pending,
    submission_ready,
)
from quasarr.downloads.backends.config import selected_backend
from quasarr.downloads.packages import delete_package, get_packages
from quasarr.providers import shared_state
from quasarr.providers.auth import require_api_key, require_browser_action
from quasarr.providers.web_server import compressed
from quasarr.web.actions import confirm_delete
from quasarr.web.packages import render_packages, render_packages_content


def _downloads():
    if mixed_mode(shared_state) or submission_ready(shared_state):
        return get_packages(shared_state)
    return None


def _pyload_ids(downloads):
    """Packages pyLoad holds, read once for the whole list."""
    if downloads is None:
        return set()
    return {job["package_id"] for job in pyload.pyload_store.jobs(shared_state)}


def setup_packages_routes(app):
    app.get("/packages/delete/<package_id>", callback=confirm_delete)

    @app.post("/packages/delete/<package_id>")
    @require_browser_action
    def delete_package_route(package_id):
        # JDownloader can lose the package ID, so the title has to come along.
        package_title = request.forms.getunicode("title") or None
        success = delete_package(shared_state, package_id, package_title)

        # Redirect back to packages page with status message via query param
        if success:
            redirect("/packages?deleted=1")
        elif removal_pending(shared_state, package_id):
            redirect("/packages?deleted=pending")
        else:
            redirect("/packages?deleted=0")

    @app.get("/api/packages/content")
    @require_api_key
    def packages_content_api():
        """AJAX endpoint - returns just the packages content HTML for background refresh."""
        downloads = _downloads()
        return compressed(
            render_packages_content(
                downloads,
                _pyload_ids(downloads),
                backend=selected_backend(shared_state),
            )
        )

    @app.get("/api/packages/status")
    @require_api_key
    def packages_status_api():
        downloads = _downloads()
        if downloads is None:
            return {
                "backend": selected_backend(shared_state),
                "connected": False,
                "linkgrabber": {"is_collecting": False, "is_stopped": True},
                "queue_count": 0,
                "history_count": 0,
            }

        return {
            "backend": selected_backend(shared_state),
            "connected": submission_ready(shared_state)
            and selected_backend(shared_state)
            not in downloads.get("unavailable_backends", []),
            "linkgrabber": downloads.get(
                "linkgrabber", {"is_collecting": False, "is_stopped": True}
            ),
            "queue_count": len(downloads.get("queue", [])),
            "history_count": len(downloads.get("history", [])),
        }

    @app.get("/packages")
    def packages_status():
        downloads = _downloads()
        return render_packages(
            downloads,
            request.query.get("deleted"),
            _pyload_ids(downloads),
            backend=selected_backend(shared_state),
        )
