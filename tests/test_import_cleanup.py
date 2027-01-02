from unittest import TestCase
from unittest.mock import Mock, patch

from loguru import logger

from quasarr.downloads.packages.import_cleanup import clean_imported_downloads
from quasarr.i18n import translate
from quasarr.providers.log import warn

_ID = "Quasarr_tv_0123456789abcdef0123456789abcdef"
_MODULE = "quasarr.downloads.packages.import_cleanup"


def _page(records, page=1, total=None):
    return {
        "records": records,
        "page": page,
        "totalRecords": len(records) if total is None else total,
    }


class ImportCleanupTests(TestCase):
    def _run(
        self,
        provider,
        item_key,
        *,
        extra_history=(),
        warning=None,
        active=False,
        removed=True,
        protocol="usenet",
    ):
        client = Mock()
        queue = {
            "downloadId": _ID.upper(),
            item_key: 12,
            "status": "completed",
            "trackedDownloadStatus": "warning",
            "trackedDownloadState": "importPending",
            "protocol": protocol,
            "statusMessages": [
                {
                    "title": "Synthetic release",
                    "messages": [
                        warning
                        or "No files found are eligible for import in /downloads/job"
                    ],
                }
            ],
        }
        pages = iter(
            [
                _page([queue], total=2),
                _page([{**queue, item_key: 13}], page=2, total=2),
                _page(
                    [
                        *({**row, "downloadId": _ID} for row in extra_history),
                        *(
                            {item_key: item, "eventType": event, "downloadId": _ID}
                            for event in ("downloadFolderImported", "grabbed")
                            for item in (12, 13)
                        ),
                    ]
                ),
            ]
        )

        def get_page(*args, **kwargs):
            warn("Synthetic polling diagnostic")
            return next(pages)

        def remove_package(*args, **kwargs):
            warn("Synthetic downloader diagnostic")
            return removed

        client._get.side_effect = get_page
        state = Mock()
        state.values = {f"{provider}_client": client}
        packages = {
            "queue": [{"nzo_id": _ID}] if active else [],
            "history": [{"status": "Completed", "nzo_id": _ID}],
        }
        with (
            patch(f"{_MODULE}.get_packages", return_value=packages),
            patch(f"{_MODULE}.delete_package", side_effect=remove_package) as delete,
        ):
            clean_imported_downloads(state)
        return delete, state

    def test_removes_confirmed_sonarr_and_radarr_downloads_by_exact_local_id(self):
        for provider, key in (("sonarr", "episodeId"), ("radarr", "movieId")):
            for protocol in ("usenet", "directDownload"):
                with self.subTest(provider=provider, protocol=protocol):
                    delete, state = self._run(provider, key, protocol=protocol)
                    delete.assert_called_once_with(state, _ID, delete_files=True)

    def test_keeps_a_download_of_another_protocol(self):
        delete, _ = self._run("sonarr", "episodeId", protocol="torrent")
        delete.assert_not_called()

    def test_keeps_season_pack_with_an_unimported_episode(self):
        delete, _ = self._run(
            "sonarr",
            "episodeId",
            extra_history=[{"episodeId": 14, "eventType": "grabbed"}],
        )
        delete.assert_not_called()

    def test_keeps_download_with_another_warning_or_active_local_job(self):
        for options in ({"warning": "Import failed"}, {"active": True}):
            with self.subTest(options=options):
                delete, _ = self._run("sonarr", "episodeId", **options)
                delete.assert_not_called()

    def test_only_successful_cleanup_is_logged(self):
        messages = []
        handler = logger.add(lambda message: messages.append(message.record["message"]))
        try:
            self._run("sonarr", "episodeId", warning="Unrelated warning")
            self._run("sonarr", "episodeId", removed=False)
            self.assertEqual(messages, [])
            self._run("sonarr", "episodeId")
            self.assertEqual(
                messages,
                [
                    translate(
                        "Cleaned up imported download {package_id}", package_id=_ID
                    )
                ],
            )
        finally:
            logger.remove(handler)
