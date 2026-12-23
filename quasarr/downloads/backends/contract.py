"""Process-local downloader interface. Public IDs stay stable across backends."""

from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from quasarr.i18n import LogMessage


@dataclass(frozen=True)
class DownloadRequest:
    package_id: str
    title: str
    urls: tuple[str, ...] = field(repr=False)
    download_password: str | None = field(default=None, repr=False)
    archive_password: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Submission:
    status: Literal["accepted", "unknown", "rejected", "unavailable"]
    reason: str = ""
    pending_removal: bool = False

    @classmethod
    def removal_pending(cls):
        """Refused because the previous download with this ID is not gone yet."""
        return cls(
            "rejected",
            LogMessage(
                "The previous download is still being removed. Try again later."
            ),
            pending_removal=True,
        )

    @property
    def transient(self):
        """Not taken now, but the same links may be accepted later."""
        return self.status == "unavailable" or self.pending_removal

    def __bool__(self):
        # An ambiguous POST is now owned. Never retry it via another candidate.
        return self.status in ("accepted", "unknown")


@dataclass
class Snapshot:
    queue: list[dict]
    history: list[dict]
    available: bool = True
    linkgrabber: dict | None = None
    # The same jobs for the native API, last known ones if not available
    records: list[dict] = field(default_factory=list)


class Downloader(Protocol):
    def submit(self, request: DownloadRequest) -> Submission: ...
    def snapshot(self, advance: bool = True) -> Snapshot: ...
    def remove(self, package_id: str, delete_files: bool = True) -> bool: ...
    def health(self) -> dict: ...


@runtime_checkable
class RemovalRetry(Protocol):
    """Downloaders whose jobs Quasarr records itself. JDownloader is not one."""

    def retry_removal(self, job) -> bool: ...
