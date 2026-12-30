"""Dispatch every request to the selected downloader. No other one is contacted."""

from quasarr.downloads.backends.contract import (
    Downloader,
    DownloadRequest,
    Submission,
)
from quasarr.i18n import LogMessage


def backend_for(shared_state, name) -> Downloader:
    if name == "jdownloader":
        from .jdownloader import JDownloaderBackend

        return JDownloaderBackend(shared_state)
    if name == "haul":
        from .config import haul_config
        from .haul import HaulBackend

        return HaulBackend(shared_state, haul_config(shared_state))
    if name == "pyload":
        from .config import pyload_config
        from .pyload import PyloadBackend

        return PyloadBackend(shared_state, pyload_config(shared_state))
    raise ValueError("Unknown downloader")


def _selected(shared_state):
    """The selected downloader and the module with its jobs.

    JDownloader keeps its own jobs, so it has no module.
    """
    from . import haul, pyload
    from .config import selected_backend

    name = selected_backend(shared_state)
    return name, {"haul": haul, "pyload": pyload}.get(name)


def active_backend(shared_state):
    name, _ = _selected(shared_state)
    return name, backend_for(shared_state, name) if name else None


def removal_pending(shared_state, package_id):
    """Whether a download was removed and its server still has to follow."""
    _, module = _selected(shared_state)
    return module is not None and module.removing(shared_state, package_id)


def existing_submission(shared_state, package_id):
    """The answer to a grab that another one already covers, or None."""
    _, module = _selected(shared_state)
    jobs = module.jobs(shared_state, package_id) if module and package_id else []
    if jobs:
        if jobs[0]["state"].startswith("removing_"):
            return Submission.removal_pending()
        return Submission("accepted")
    from . import jd_submissions

    return jd_submissions.existing(shared_state, package_id)


def owner_for_delete(shared_state, package_id):
    """The selected downloader if it may hold this package, or None."""
    name, module = _selected(shared_state)
    if module and not module.owns(shared_state, package_id, include_removed=True):
        return None
    return name


def contains(shared_state, package_id):
    name, module = _selected(shared_state)
    if module:
        return module.owns(shared_state, package_id) and not module.removing(
            shared_state, package_id
        )
    return name is not None and backend_for(shared_state, name).contains(package_id)


def submit(shared_state, request: DownloadRequest) -> Submission:
    from . import jd_submissions

    with jd_submissions.grab():
        return _submit(shared_state, request)


def _submit(shared_state, request):
    from .jd_connection import mark_lost

    name, module = _selected(shared_state)
    if module and request.package_id:
        for job in module.jobs(shared_state, request.package_id):
            if job["state"].startswith("removing_"):
                # Only this job. A parallel grab may have replaced it by now.
                backend_for(shared_state, name).retry_removal(job)
    result = existing_submission(shared_state, request.package_id)
    if result is None:
        # The retry can take a while, so the selection may have changed.
        name, _ = _selected(shared_state)
        if name is None:
            return Submission("unavailable", LogMessage("Choose a downloader first."))
        # Every backend rechecks selection and ownership under the settings lock.
        result = backend_for(shared_state, name).submit(request)
    if result.status == "unavailable":
        mark_lost()
    return result


def submission_ready(shared_state):
    from .config import selected_backend
    from .lifecycle import haul_health, jd_health, pyload_health

    health = {
        "haul": haul_health,
        "jdownloader": jd_health,
        "pyload": pyload_health,
    }.get(selected_backend(shared_state))
    return health is not None and health(shared_state)["ready"]
