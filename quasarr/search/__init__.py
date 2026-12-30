# -*- coding: utf-8 -*-
# Quasarr
# Project by https://github.com/rix1337

import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Lock

from quasarr.constants import (
    SEARCH_BROWSER_GRACE_SECONDS,
    SEARCH_CAT_BOOKS,
    SEARCH_CAT_MOVIES,
    SEARCH_CAT_MUSIC,
    SEARCH_CAT_SHOWS,
    SEARCH_FANOUT_DEADLINE_SECONDS,
)
from quasarr.i18n import translate
from quasarr.providers.imdb_metadata import get_imdb_metadata
from quasarr.providers.log import (
    debug,
    get_source_logger,
    info,
    trace,
    trace_enabled,
    warn,
)
from quasarr.providers.solver_transport import browser_was_busy, track_browser_busy
from quasarr.search.sources import get_sources
from quasarr.search.sources.helpers.search_source import AbstractSearchSource
from quasarr.storage.categories import get_search_category_sources
from quasarr.storage.publish_dates import EstimatedDate, store_dates

# Share workers across requests so excess searches wait for an available worker.
_search_pool = ThreadPoolExecutor(max_workers=64)


def _store_fallback_dates(releases):
    estimated = [
        release["details"]
        for release in releases
        if isinstance(release["details"].get("date"), EstimatedDate)
    ]
    dates = store_dates([details["date"] for details in estimated])
    for details, date in zip(estimated, dates, strict=True):
        details["date"] = date


def _run_source_search(func, future, cache_meta, deadline):
    if not future.set_running_or_notify_cancel():
        return
    try:
        with track_browser_busy(until=deadline + SEARCH_BROWSER_GRACE_SECONDS):
            result = func()
            complete = browser_was_busy() is None
        # here, so a source that outlives the response still stores its dates
        _store_fallback_dates(result)
        # what a busy browser left out must be found by the next search
        if cache_meta and complete:
            key, ttl = cache_meta
            search_cache.set(key, result, ttl=ttl)
        future.set_result(result)
    except BaseException as error:
        future.set_exception(error)


def get_search_results(
    shared_state,
    request_from,
    search_category,
    imdb_id="",
    search_phrase="",
    season=None,
    episode=None,
    offset=0,
    limit=1000,
    deadline=None,
):
    from quasarr.providers.utils import (
        determine_search_category,
        get_base_search_category_id,
        get_search_behavior_category,
        get_search_cache_owner_category,
        get_search_capability_category,
        parse_episode_date,
        release_matches_search_category,
    )

    sources = get_sources()

    if imdb_id and not imdb_id.startswith("tt"):
        imdb_id = f"tt{imdb_id}"

    episode_date = parse_episode_date(season, episode)
    if episode_date:
        season = None
        episode = None

    # Determine search category if not provided
    if not search_category:
        search_category = determine_search_category(request_from)

    # Resolve base category for logic (Movies, TV, etc.).
    base_search_category = (
        get_base_search_category_id(search_category) or search_category
    )
    behavior_search_category = (
        get_search_behavior_category(search_category) or search_category
    )

    if base_search_category == SEARCH_CAT_MOVIES:
        from quasarr.providers.radarr_api import get_client as get_radarr_client

        if get_radarr_client(shared_state) is None:
            warn(translate("Movie search unavailable: Radarr is not configured"))
            return []
    elif base_search_category == SEARCH_CAT_SHOWS:
        from quasarr.providers.sonarr_api import get_client as get_sonarr_client

        if get_sonarr_client(shared_state) is None:
            warn(translate("TV search unavailable: Sonarr is not configured"))
            return []

    # Anchored before metadata warming: sources derive their own budget from this,
    # so starting the clock after the warming would let a source outlive the
    # deadline by however long the warming took.
    start_time = time.time()

    if imdb_id and (deadline is None or time.time() < deadline):
        # A failed refresh is not cached, so every category of a multi-category
        # request would otherwise pay the Arr client timeout again, past the
        # ceiling the deadline exists to hold.
        get_imdb_metadata(shared_state, imdb_id, base_search_category)

    capability_category = get_search_capability_category(search_category)
    is_custom_search_category = False
    try:
        is_custom_search_category = int(search_category) >= 100000
    except (TypeError, ValueError):
        pass
    # Cache keys are shared at the cache-family owner level.
    # Multi-category callers should execute same-family categories in ascending order
    # so the lowest category populates cache before stricter siblings run.
    cache_key_category = (
        search_category
        if is_custom_search_category
        else get_search_cache_owner_category(behavior_search_category)
    )

    # Filter out sources that are not in the search category's whitelist
    # We use the original search_category ID here to get the specific whitelist
    whitelisted_sources = get_search_category_sources(search_category)

    if whitelisted_sources:
        debug(
            translate(
                "Using whitelist for category <g>{search_category}</g>: {value}",
                search_category=search_category,
                value=", ".join([s.upper() for s in whitelisted_sources]),
            )
        )

    search_executor = SearchExecutor(deadline=deadline)

    # Config retrieval
    config = shared_state.values["config"]("Hostnames")

    use_pagination = True

    # Use base_search_category for logic branching
    if imdb_id:
        stype = translate("IMDb-ID <y>{imdb_id}</y>", imdb_id=imdb_id)

        if season:
            stype += f" <g>S{season}</g>"
        if episode:
            stype += f"{'' if season else ' '}<e>E{episode}</e>"
        if episode_date:
            stype += f" <g>{episode_date:%Y}</g>-<e>{episode_date:%m}</e>-<y>{episode_date:%d}</y>"

        if base_search_category in [SEARCH_CAT_MOVIES, SEARCH_CAT_SHOWS]:
            args = (shared_state, start_time, behavior_search_category)
            for source in sources.values():
                source_logger = get_source_logger(source.initials)

                if not (
                    getattr(source, "custom_hostname", None)
                    or config.get(source.initials)
                ):
                    source_logger.trace(translate("Hostname missing in config"))
                    continue

                if capability_category not in source.supported_categories:
                    source_logger.trace(
                        translate(
                            "Category <g>{capability_category}</g> not supported",
                            capability_category=capability_category,
                        )
                    )
                    continue

                if whitelisted_sources and source.initials not in whitelisted_sources:
                    source_logger.trace(
                        translate(
                            "Category <g>{search_category}</g> not whitelisted",
                            search_category=search_category,
                        )
                    )
                    continue

                if not source.supports_imdb:
                    source_logger.warn(translate("IMDb ID unsupported"))
                    continue

                if episode and not season and not source.supports_absolute_numbering:
                    source_logger.trace(
                        translate("Search with absolute EP number unsupported")
                    )
                    continue

                kwargs = {
                    "search_string": imdb_id,
                    "season": season,
                    "episode": episode,
                }

                if episode_date:
                    if not source.supports_date_numbering:
                        source_logger.trace(translate("Search with date unsupported"))
                        continue

                    kwargs["episode_date"] = episode_date

                search_executor.add(
                    source,
                    args,
                    kwargs,
                    use_cache=True,
                    cache_category=cache_key_category,
                )
        else:
            warn(
                translate(
                    "{stype} is not supported for <d>{request_from}</d>, category: {search_category} (Base: {base_search_category})",
                    stype=stype,
                    request_from=request_from,
                    search_category=search_category,
                    base_search_category=base_search_category,
                )
            )

    elif search_phrase:
        stype = translate(
            "Search-Phrase <b>{search_phrase}</b>", search_phrase=search_phrase
        )
        if base_search_category in [SEARCH_CAT_BOOKS, SEARCH_CAT_MUSIC]:
            args = (shared_state, start_time, behavior_search_category)
            kwargs = {"search_string": search_phrase}
            for source in sources.values():
                source_logger = get_source_logger(source.initials)

                if not (
                    getattr(source, "custom_hostname", None)
                    or config.get(source.initials)
                ):
                    source_logger.trace(translate("Hostname missing in config"))
                    continue

                if capability_category not in source.supported_categories:
                    source_logger.trace(
                        translate(
                            "Category <g>{capability_category}</g> not supported",
                            capability_category=capability_category,
                        )
                    )
                    continue

                if whitelisted_sources and source.initials not in whitelisted_sources:
                    source_logger.trace(
                        translate(
                            "Category <g>{search_category}</g> not whitelisted",
                            search_category=search_category,
                        )
                    )
                    continue

                if not source.supports_phrase:
                    source_logger.warn(translate("Search phrase unsupported"))
                    continue

                search_executor.add(
                    source,
                    args,
                    kwargs,
                    use_cache=True,
                    cache_category=cache_key_category,
                )
        else:
            warn(
                translate(
                    "{stype} is not supported for <d>{request_from}</d>, category: {search_category} (Base: {base_search_category})",
                    stype=stype,
                    request_from=request_from,
                    search_category=search_category,
                    base_search_category=base_search_category,
                )
            )

    else:
        stype = translate("<b>Feed</b> search")
        args = (shared_state, start_time, behavior_search_category)
        kwargs = {}
        use_pagination = False
        for source in sources.values():
            source_logger = get_source_logger(source.initials)

            if not (
                getattr(source, "custom_hostname", None) or config.get(source.initials)
            ):
                source_logger.trace(translate("Hostname missing in config"))
                continue

            if capability_category not in source.supported_categories:
                source_logger.trace(
                    translate(
                        "Category <g>{capability_category}</g> not supported",
                        capability_category=capability_category,
                    )
                )
                continue

            if whitelisted_sources and source.initials not in whitelisted_sources:
                source_logger.trace(
                    translate(
                        "Category <g>{search_category}</g> not whitelisted",
                        search_category=search_category,
                    )
                )
                continue

            search_executor.add(
                source,
                args,
                kwargs,
                use_cache=True,
                ttl=60,
                action="feed",
                cache_category=cache_key_category,
            )

    debug(
        translate(
            "Starting <g>{count}</g> searches for {stype}",
            count=len(search_executor.searches),
            stype=stype,
        )
    )

    # Unpack the new return values (all_cached, min_ttl)
    results, status_bar, all_cached, min_ttl = search_executor.run_all()

    elapsed_time = time.time() - start_time

    # Sort results by date (newest first)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

    def get_date(item):
        try:
            dt = parsedate_to_datetime(item.get("details", {}).get("date", ""))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            return epoch

    results.sort(key=get_date, reverse=True)

    filtered_results = [
        release
        for release in results
        if release_matches_search_category(
            search_category,
            release.get("details", {}).get("title", ""),
        )
    ]
    filtered_out_count = len(results) - len(filtered_results)
    if filtered_out_count > 0:
        debug(
            translate(
                "Filtered out <r>{filtered_out_count}</r> releases by title rules for category <g>{search_category}</g>",
                filtered_out_count=filtered_out_count,
                search_category=search_category,
            )
        )
    results = filtered_results

    # Calculate pagination for logging and return
    total_count = len(results)

    # Slicing
    if use_pagination:
        sliced_results = results[offset : offset + limit]
    else:
        sliced_results = results

    if sliced_results and trace_enabled():
        trace(
            translate(
                "First {count} results sorted by date:", count=len(sliced_results)
            )
        )
        for i, res in enumerate(sliced_results):
            details = res.get("details", {})
            trace(f"{i + 1}. {details.get('date')} | {details.get('title')}")

    # Formatting for log (1-based index for humans)
    log_start = min(offset + 1, total_count) if total_count > 0 else 0
    log_end = min(offset + limit, total_count) if use_pagination else total_count

    # Logic to switch between "Time taken" and "from cache"
    if all_cached:
        time_info = translate("from cache ({remaining}s left)", remaining=int(min_ttl))
    else:
        time_info = translate(
            "Time taken: {elapsed_time:.2f} seconds", elapsed_time=elapsed_time
        )

    info(
        translate(
            "Providing releases <g>{log_start}-{log_end}</g> of <g>{total_count}</g> to <d>{request_from}</d> for {stype}{status_bar} <blue>{time_info}</blue>",
            log_start=log_start,
            log_end=log_end,
            total_count=total_count,
            request_from=request_from,
            stype=stype,
            status_bar=status_bar,
            time_info=time_info,
        )
    )

    return sliced_results


class SearchExecutor:
    def __init__(self, deadline=None):
        self.searches = []
        # Absolute time this fan-out must be answered by. Callers that run several
        # executors for one *arr request pass their own so the runs share a single
        # deadline instead of each starting a fresh one.
        self.deadline = (
            deadline
            if deadline is not None
            else time.time() + SEARCH_FANOUT_DEADLINE_SECONDS
        )

    def add(
        self,
        source: AbstractSearchSource,
        args,
        kwargs,
        use_cache=False,
        ttl=300,
        action="search",
        cache_category=None,
    ):
        key_args = list(args)
        key_args[1] = None
        if cache_category is not None and len(key_args) >= 3:
            key_args[2] = cache_category
        key_args = tuple(key_args)
        key = hash((source.initials, action, key_args, frozenset(kwargs.items())))
        self.searches.append(
            (
                key,
                lambda: getattr(source, action)(*args, **kwargs),
                use_cache,
                ttl,
                source.initials,
            )
        )

    def run_all(self):
        results = []
        future_to_meta = {}

        # Track cache state
        all_cached = len(self.searches) > 0
        min_ttl = float("inf")
        bar_str = ""  # Initialize to prevent UnboundLocalError on full cache

        deadline = self.deadline
        current_index = 0
        pending_futures = []
        skipped_badges = []

        for key, func, use_cache, ttl, source_name in self.searches:
            cached_result = None
            exp = 0

            if use_cache:
                # Get both result and expiry
                cached_result, exp = search_cache.get(key)

            if cached_result is not None:
                get_source_logger(source_name).debug(
                    translate("Using cached result with cache_key '{key}'", key=key)
                )
                results.extend(cached_result)

                # Calculate TTL for this cached item
                ttl_left = exp - time.time()
                if ttl_left < min_ttl:
                    min_ttl = ttl_left
            else:
                all_cached = False
                if time.time() >= deadline:
                    # Nothing left to spend. Starting the work anyway would
                    # only detach a worker whose result this response can no
                    # longer use, and hit the source a second time for it.
                    skipped_badges.append(
                        f"<bg yellow><black>{source_name.upper()}</black></bg yellow>"
                    )
                    get_source_logger(source_name).warn(
                        translate("Not started, this request is already out of time")
                    )
                    continue

                future = Future()
                cache_meta = (key, ttl) if use_cache else None
                try:
                    _search_pool.submit(
                        _run_source_search, func, future, cache_meta, deadline
                    )
                except RuntimeError as error:
                    # submit can enqueue the callable before starting a worker.
                    if future.cancel():
                        skipped_badges.append(
                            f"<bg red><white>{source_name.upper()}</white></bg red>"
                        )
                        get_source_logger(source_name).warn(
                            translate("Search error: {e}", e=error)
                        )
                        continue

                future_to_meta[future] = (current_index, source_name)
                pending_futures.append(future)
                current_index += 1

        results_badges = [""] * len(pending_futures)
        if pending_futures:
            collected = set()

            def collect(future):
                collected.add(future)
                index, source_name = future_to_meta[future]
                try:
                    res = future.result()
                    if res and len(res) > 0:
                        badge = (
                            f"<bg green><black>{source_name.upper()}</black></bg green>"
                        )
                    else:
                        get_source_logger(source_name).debug(
                            translate("❌ No results returned")
                        )
                        badge = (
                            f"<bg black><white>{source_name.upper()}</white></bg black>"
                        )

                    results_badges[index] = badge
                    results.extend(res)
                except Exception as e:
                    results_badges[index] = (
                        f"<bg red><white>{source_name.upper()}</white></bg red>"
                    )
                    get_source_logger(source_name).warn(
                        translate("Search error: {e}", e=e)
                    )

            try:
                for future in as_completed(
                    pending_futures, timeout=max(0.1, deadline - time.time())
                ):
                    collect(future)
            except FutureTimeoutError:
                # Radarr and Sonarr drop an indexer that outlives their own
                # request timeout, so answer with whatever is ready instead of
                # waiting for the straggler.
                for future in pending_futures:
                    if future in collected:
                        continue
                    if future.done():
                        collect(future)
                        continue

                    # Only stops work still queued. Left in the pool, it would
                    # run for nobody and hold up the searches behind it.
                    future.cancel()
                    index, source_name = future_to_meta[future]
                    results_badges[index] = (
                        f"<bg yellow><black>{source_name.upper()}</black></bg yellow>"
                    )
                    get_source_logger(source_name).warn(
                        translate(
                            "Dropped from this response after {search_fanout_deadline_seconds}s",
                            search_fanout_deadline_seconds=SEARCH_FANOUT_DEADLINE_SECONDS,
                        )
                    )

        if results_badges or skipped_badges:
            bar_str = f" [{' '.join(results_badges + skipped_badges)}]"

        return results, bar_str, all_cached, min_ttl


class SearchCache:
    def __init__(self):
        self.last_cleaned = time.time()
        self.cache = {}
        self._lock = Lock()

    def clean(self, now):
        with self._lock:
            self._clean_locked(now)

    def _clean_locked(self, now):
        if now - self.last_cleaned < 60:
            return
        keys_to_delete = [k for k, (_, exp) in self.cache.items() if now >= exp]
        for k in keys_to_delete:
            del self.cache[k]
        self.last_cleaned = now

    def get(self, key):
        now = time.time()
        with self._lock:
            val, exp = self.cache.get(key, (None, 0))
            if now < exp:
                return (val, exp)

            # Clean up stale key opportunistically.
            if key in self.cache:
                del self.cache[key]
            return (None, 0)

    def set(self, key, value, ttl=300):
        now = time.time()
        with self._lock:
            self.cache[key] = (value, now + ttl)
            self._clean_locked(now)


search_cache = SearchCache()


def _get_release_dedupe_key(release):
    details = release.get("details", {}) if isinstance(release, dict) else {}

    link = str(details.get("link", "") or "").strip()
    if not link:
        return None
    return ("link", link)


def _dedupe_releases(releases):
    deduped = []
    seen = set()
    removed = 0

    for release in releases:
        key = _get_release_dedupe_key(release)
        if key is None:
            # Be conservative: keep entries without stable identity.
            deduped.append(release)
            continue
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        deduped.append(release)

    return deduped, removed


def search_categories(requested_categories, offset, limit, search_runner):
    """Run one search across one or more search categories.

    search_runner(category_id, offset, limit) searches a single category.
    Categories sharing a cache family run in sequence from the lowest ID so
    the least restrictive one populates the cache; families run in parallel.
    Both the Newznab-compatible API and the native API search through here.
    """
    from quasarr.providers.utils import (
        format_search_cache_family_groups,
        get_search_cache_family_groups,
        order_search_categories_for_execution,
    )

    search_categories = order_search_categories_for_execution(requested_categories)
    cache_family_groups = get_search_cache_family_groups(requested_categories)

    if not search_categories:
        return []
    if len(search_categories) == 1:
        return search_runner(search_categories[0], offset, limit)

    debug(
        translate(
            "Executing multi-category search request <g>{requested_cat}</g> as categories <g>{value}</g> with cache groups <g>{format_search_cache_family_groups}</g>",
            requested_cat=",".join(str(cat) for cat in requested_categories),
            value=",".join((str(cat) for cat in search_categories)),
            format_search_cache_family_groups=format_search_cache_family_groups(
                cache_family_groups
            ),
        )
    )

    # Run each cache-sharing family in sequence to ensure
    # lower/less-restrictive categories populate cache first.
    # Different families can run independently.
    fetch_limit = max(offset + limit, 1000)

    def run_cache_group(group_categories):
        group_results = []
        for category_id in group_categories:
            group_results.extend(search_runner(category_id, 0, fetch_limit))
        return group_results

    combined_results = []
    if len(cache_family_groups) == 1:
        combined_results = run_cache_group(search_categories)
    else:
        group_results = {}
        with ThreadPoolExecutor(max_workers=len(cache_family_groups)) as executor:
            futures = {
                executor.submit(run_cache_group, group_categories): owner
                for owner, group_categories in cache_family_groups
            }
            for future in as_completed(futures):
                owner = futures[future]
                group_results[owner] = future.result()

        for owner, _ in cache_family_groups:
            combined_results.extend(group_results.get(owner, []))

    deduped_results, removed_duplicates = _dedupe_releases(combined_results)
    if removed_duplicates > 0:
        debug(
            translate(
                "Removed duplicate releases from multi-category response: <r>{removed_duplicates}</r> duplicate entries filtered",
                removed_duplicates=removed_duplicates,
            )
        )

    return deduped_results[offset : offset + limit]
