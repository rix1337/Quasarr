"""Resolve new work separately from existing package ownership."""

from quasarr.downloads.backends.contract import Downloader, DownloadRequest, Submission
from quasarr.i18n import LogMessage


def backend_for(shared_state, name) -> Downloader:
    if name == "jdownloader":
        from .jdownloader import JDownloaderBackend

        return JDownloaderBackend(shared_state)
    if name == "haul":
        from .config import haul_config
        from .haul import HaulBackend

        return HaulBackend(shared_state, haul_config(shared_state))
    raise ValueError("Unknown downloader")


def mixed_mode(shared_state):
    from .config import haul_config, selected_backend

    return selected_backend(shared_state) == "haul" or bool(haul_config(shared_state))


def active_backends(shared_state):
    from .config import jd_enabled, selected_backend
    from .haul import has_jobs

    if jd_enabled(shared_state):
        yield "jdownloader", backend_for(shared_state, "jdownloader")
    if selected_backend(shared_state) == "haul" or has_jobs(shared_state):
        yield "haul", backend_for(shared_state, "haul")


def owner_for_delete(shared_state, package_id):
    from .config import jd_enabled
    from .haul import owns

    if owns(shared_state, package_id, include_removed=True):
        return "haul"
    if jd_enabled(shared_state):
        return "jdownloader"
    return None


def contains(shared_state, package_id):
    from .config import jd_enabled
    from .haul import owns

    if owns(shared_state, package_id):
        return True
    if not jd_enabled(shared_state):
        return False
    return backend_for(shared_state, "jdownloader").contains(package_id)


def submit(shared_state, request: DownloadRequest) -> Submission:
    from .config import selected_backend
    from .haul import forget_receipt, owns
    from .jd_connection import mark_lost

    if owns(shared_state, request.package_id):
        return Submission("accepted")
    name = selected_backend(shared_state)
    if name is None:
        return Submission("unavailable", LogMessage("Choose a downloader first."))
    backend = backend_for(shared_state, name)
    receipt = name != "haul" and owns(
        shared_state, request.package_id, include_removed=True
    )
    # Haul rechecks the selected instance under the settings lock at claim time.
    result = backend.submit(request)
    if result.status == "unavailable":
        mark_lost()
    if result and receipt:
        forget_receipt(shared_state, request.package_id)
    return result


def any_ready(shared_state):
    """Whether at least one downloader that may hold jobs can be reached."""
    from .lifecycle import haul_health, jd_health

    return jd_health(shared_state)["ready"] or haul_health(shared_state)["ready"]


def submission_ready(shared_state):
    from .config import selected_backend
    from .lifecycle import haul_health, jd_health

    health = {"haul": haul_health, "jdownloader": jd_health}.get(
        selected_backend(shared_state)
    )
    return health is not None and health(shared_state)["ready"]
