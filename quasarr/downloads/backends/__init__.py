"""Resolve new work separately from existing package ownership."""

from quasarr.downloads.backends.contract import (
    Downloader,
    DownloadRequest,
    RemovalRetry,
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


def _job_modules():
    """Downloaders whose jobs Quasarr records itself. JDownloader keeps its own."""
    from . import haul, pyload

    return {"haul": haul, "pyload": pyload}


def _job_owner(shared_state, package_id, include_removed=False):
    modules = _job_modules().items()
    # A live job outweighs the receipt of one removed from another downloader.
    for removed in (False, True) if include_removed else (False,):
        for name, module in modules:
            if module.owns(shared_state, package_id, include_removed=removed):
                return name
    return None


def removal_pending(shared_state, package_id):
    """Whether a download was removed and its server still has to follow."""
    return any(
        module.removing(shared_state, package_id) for module in _job_modules().values()
    )


def _current_jobs(shared_state, package_id, skip=None):
    if not package_id:
        return []
    return [
        (name, job)
        for name, module in _job_modules().items()
        if name != skip
        for job in module.jobs(shared_state, package_id)
    ]


def existing_submission(shared_state, package_id, skip=None):
    """The answer to a grab that another job already covers, or None."""
    jobs = _current_jobs(shared_state, package_id, skip)
    if any(not job["state"].startswith("removing_") for _, job in jobs):
        return Submission("accepted")
    if jobs:
        return Submission(
            "rejected",
            LogMessage(
                "The previous download is still being removed. Try again later."
            ),
        )
    return None


def mixed_mode(shared_state):
    from .config import haul_config, pyload_config, selected_backend

    return selected_backend(shared_state) in _job_modules() or bool(
        haul_config(shared_state) or pyload_config(shared_state)
    )


def active_backends(shared_state):
    from .config import jd_enabled, selected_backend

    if jd_enabled(shared_state):
        yield "jdownloader", backend_for(shared_state, "jdownloader")
    selected = selected_backend(shared_state)
    for name, module in _job_modules().items():
        if selected == name or module.has_jobs(shared_state):
            yield name, backend_for(shared_state, name)


def owner_for_delete(shared_state, package_id):
    from .config import jd_enabled

    owner = _job_owner(shared_state, package_id, include_removed=True)
    if owner:
        return owner
    if jd_enabled(shared_state):
        return "jdownloader"
    return None


def contains(shared_state, package_id):
    from .config import jd_enabled

    if _job_owner(shared_state, package_id):
        return not removal_pending(shared_state, package_id)
    if not jd_enabled(shared_state):
        return False
    return backend_for(shared_state, "jdownloader").contains(package_id)


def submit(shared_state, request: DownloadRequest) -> Submission:
    from .config import selected_backend
    from .jd_connection import mark_lost

    for owner, job in _current_jobs(shared_state, request.package_id):
        if job["state"].startswith("removing_"):
            backend = backend_for(shared_state, owner)
            if isinstance(backend, RemovalRetry):
                # Only this job. A parallel grab may have replaced it by now.
                backend.retry_removal(job)
    # Read the selection first: a job claimed before a switch is then seen below.
    name = selected_backend(shared_state)
    existing = existing_submission(shared_state, request.package_id)
    if existing is not None:
        return existing
    if name is None:
        return Submission("unavailable", LogMessage("Choose a downloader first."))
    # Haul and pyLoad recheck selection and ownership under the settings lock.
    result = backend_for(shared_state, name).submit(request)
    if result.status == "unavailable":
        mark_lost()
    if result:
        for other, module in _job_modules().items():
            if other != name:
                module.forget_receipt(shared_state, request.package_id)
    return result


def any_ready(shared_state):
    """Whether at least one downloader that may hold jobs can be reached."""
    from .lifecycle import haul_health, jd_health, pyload_health

    return any(
        health(shared_state)["ready"]
        for health in (jd_health, haul_health, pyload_health)
    )


def submission_ready(shared_state):
    from .config import selected_backend
    from .lifecycle import haul_health, jd_health, pyload_health

    health = {
        "haul": haul_health,
        "jdownloader": jd_health,
        "pyload": pyload_health,
    }.get(selected_backend(shared_state))
    return health is not None and health(shared_state)["ready"]
