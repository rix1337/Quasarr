from abc import ABC, abstractmethod

from quasarr.providers import shared_state
from quasarr.search.sources.helpers.search_release import SearchRelease


class AbstractSearchSource(ABC):
    # Set only by user-defined sources, whose hostname is not in Quasarr.ini.
    custom_hostname = None

    @property
    @abstractmethod
    def initials(self) -> str:
        pass

    @property
    @abstractmethod
    def language(self) -> str:
        """Two-letter content language of the source ("de", "en", "fr")."""
        pass

    @property
    @abstractmethod
    def supports_imdb(self) -> bool:
        pass

    @property
    @abstractmethod
    def supports_phrase(self) -> bool:
        pass

    @property
    def supports_absolute_numbering(self) -> bool:
        return False

    @property
    def supports_date_numbering(self) -> bool:
        return False

    @property
    @abstractmethod
    def supported_categories(self) -> list[int]:
        pass

    @property
    def requires_login(self) -> bool:
        return False

    @property
    def requires_account(self) -> bool:
        """The source needs a registered user account to be usable."""
        return False

    @property
    def invite_only(self) -> bool:
        """Account creation requires an invitation (no open registration)."""
        return False

    @property
    def requires_browser_solver(self) -> bool:
        """The source needs the browser to be usable."""
        return False

    @property
    def requires_radarr(self) -> bool:
        from quasarr.constants import SEARCH_CAT_MOVIES

        return SEARCH_CAT_MOVIES in self.supported_categories

    @property
    def requires_sonarr(self) -> bool:
        from quasarr.constants import SEARCH_CAT_SHOWS

        return SEARCH_CAT_SHOWS in self.supported_categories

    @abstractmethod
    def search(
        self,
        shared_state: shared_state,
        start_time: float,
        search_category: str,
        search_string: str = "",
        season: int = None,
        episode: int = None,
    ) -> list[SearchRelease]:
        pass

    @abstractmethod
    def feed(
        self,
        shared_state: shared_state,
        start_time: float,
        search_category: str,
    ) -> list[SearchRelease]:
        pass
