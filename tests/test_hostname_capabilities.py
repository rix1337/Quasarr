import inspect
import unittest

from quasarr.constants import SEARCH_CAT_MOVIES, SEARCH_CAT_SHOWS
from quasarr.providers.html_images import FLAG_SVGS, LANGUAGE_FLAG_EMOJI
from quasarr.search.sources import get_sources
from quasarr.search.sources.helpers import get_source_metadata

# Languages the sites page knows how to render a flag for. Every source must declare
# one of these so its row gets a flag instead of a blank.
ALLOWED_LANGUAGES = {"de", "en", "fr"}


class SourceLanguageContractTests(unittest.TestCase):
    def test_every_source_declares_a_known_language(self):
        for key, source in get_sources().items():
            with self.subTest(source=key):
                self.assertIn(
                    source.language,
                    ALLOWED_LANGUAGES,
                    f"{key.upper()} declares unsupported language {source.language!r}",
                )

    def test_flag_assets_cover_every_used_language(self):
        used = {source.language for source in get_sources().values()}
        for language in used:
            with self.subTest(language=language):
                self.assertIn(language, LANGUAGE_FLAG_EMOJI)
                self.assertIn(language, FLAG_SVGS)

    def test_date_numbering_sources_accept_shared_date_context(self):
        for key, source in get_sources().items():
            if (
                SEARCH_CAT_SHOWS not in source.supported_categories
                or not source.supports_date_numbering
            ):
                continue
            with self.subTest(source=key):
                self.assertIn(
                    "episode_date",
                    inspect.signature(source.search).parameters,
                )

    def test_date_numbering_enabled_for_all_compatible_tv_sources(self):
        expected = {
            "by",
            "dd",
            "dl",
            "he",
            "sj",
            "sl",
            "wd",
        }
        actual = {
            key
            for key, source in get_sources().items()
            if SEARCH_CAT_SHOWS in source.supported_categories
            and source.supports_date_numbering
        }
        self.assertEqual(expected, actual)

    def test_every_source_declares_date_numbering_capability(self):
        for key, source in get_sources().items():
            with self.subTest(source=key):
                self.assertIn(
                    "supports_date_numbering",
                    source.__class__.__dict__,
                )
                self.assertIsInstance(source.supports_date_numbering, bool)


class SourceMetadataTests(unittest.TestCase):
    def test_metadata_exposes_expected_keys_for_every_source(self):
        expected_keys = {
            "language",
            "categories",
            "supports_imdb",
            "requires_login",
            "requires_account",
            "invite_only",
            "requires_browser_solver",
            "requires_radarr",
            "requires_sonarr",
        }
        metadata = get_source_metadata()
        self.assertEqual(set(metadata), set(get_sources()))
        for key, meta in metadata.items():
            with self.subTest(source=key):
                self.assertEqual(set(meta), expected_keys)

    def test_metadata_mirrors_source_attributes(self):
        sources = get_sources()
        metadata = get_source_metadata()
        for key, meta in metadata.items():
            source = sources[key]
            with self.subTest(source=key):
                self.assertEqual(meta["language"], source.language)
                self.assertEqual(meta["categories"], list(source.supported_categories))
                self.assertEqual(meta["requires_login"], source.requires_login)
                self.assertEqual(meta["requires_account"], source.requires_account)
                self.assertEqual(meta["invite_only"], source.invite_only)
                self.assertEqual(
                    meta["requires_browser_solver"], source.requires_browser_solver
                )
                self.assertEqual(meta["requires_radarr"], source.requires_radarr)
                self.assertEqual(meta["requires_sonarr"], source.requires_sonarr)

    def test_metadata_marks_clear_browser_solver_sources(self):
        metadata = get_source_metadata()
        self.assertTrue(metadata["al"]["requires_browser_solver"])
        self.assertTrue(metadata["rm"]["requires_browser_solver"])
        self.assertTrue(metadata["sl"]["requires_browser_solver"])
        self.assertTrue(metadata["wd"]["requires_browser_solver"])

    def test_movie_and_tv_categories_derive_arr_requirements(self):
        for key, source in get_sources().items():
            with self.subTest(source=key):
                self.assertEqual(
                    SEARCH_CAT_MOVIES in source.supported_categories,
                    source.requires_radarr,
                )
                self.assertEqual(
                    SEARCH_CAT_SHOWS in source.supported_categories,
                    source.requires_sonarr,
                )


if __name__ == "__main__":
    unittest.main()
