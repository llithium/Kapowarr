# -*- coding: utf-8 -*-

"""
Search for volumes/issues and fetch metadata for them on ComicVine
"""

from asyncio import gather, get_running_loop, run, sleep
from collections import OrderedDict
from json import JSONDecodeError
from threading import Lock
from time import monotonic
from typing import (Any, AsyncGenerator, Callable, Dict, Iterable,
                    List, Mapping, Sequence, Tuple, Union)

from aiohttp import ContentTypeError
from aiohttp.client_exceptions import ClientError
from bs4 import BeautifulSoup, Tag

from backend.base.custom_exceptions import (CVRateLimitReached, CVUnreachable,
                                            InvalidComicVineApiKey,
                                            VolumeNotMatched)
from backend.base.definitions import (Constants, FilenameData, IssueMetadata,
                                      T, VolumeMatch, VolumeMetadata)
from backend.base.file_extraction import (extract_issue_number,
                                          extract_volume_number, volume_regex)
from backend.base.helpers import (AsyncSession, Session, batched,
                                  first_of_range, force_range, force_suffix,
                                  normalise_string, normalise_year,
                                  to_full_string_cv_id, to_number_cv_id,
                                  to_string_cv_id)
from backend.base.logging import LOGGER
from backend.implementations.matching import select_best_volume_result_for_file
from backend.implementations.volume_search import (VolumeQuery,
                                                   expand_abbreviation,
                                                   extract_cv_volume_id,
                                                   get_misspelled_word,
                                                   has_good_title,
                                                   is_foreign_edition,
                                                   parse_volume_query,
                                                   put_series_parts_first,
                                                   rank_volumes,
                                                   separate_joined_words)
from backend.internals.db import get_db
from backend.internals.settings import Settings

headers = {'h2', 'h3', 'h4', 'h5', 'h6'}
lists = {'ul', 'ol'}

# ComicVine does not consistently populate the deck field that normally
# identifies a series' editorial volume number. Keep verified exceptions keyed
# by ComicVine's stable volume ID so similarly named series cannot collide.
_comicvine_volume_number_overrides = {
    4363: 3,   # Green Lantern (1990)
    18216: 4,  # Green Lantern (2005)
    26374: 3,  # Gen 13 (2002)
    18560: 4,  # Gen 13 (2006)
    60768: 2,  # Aphrodite IX (2013)
}


class _ComicVineRequestGate:
    """Serialize and pace ComicVine API calls across asyncio event loops.

    Kapowarr can run separate asyncio loops in Flask worker threads and several
    ComicVine call sites intentionally build batches with ``gather``. A normal
    ``asyncio.Lock`` cannot safely coordinate those independent loops, so the
    process-wide lock is acquired in an executor thread. Holding the lock for
    the complete metadata request guarantees that only one ComicVine API call
    is in flight at a time, while cover-image requests remain unaffected.
    """

    def __init__(
        self,
        min_interval: float = 1.1,
        cooldown: float = 60.0
    ) -> None:
        self.min_interval = min_interval
        self.cooldown = cooldown
        self._lock = Lock()
        self._last_request_at = 0.0
        self._blocked_until = 0.0

    async def acquire(self) -> None:
        loop = get_running_loop()
        await loop.run_in_executor(None, self._lock.acquire)

        now = monotonic()
        if now < self._blocked_until:
            self._lock.release()
            raise CVRateLimitReached

        wait_time = max(
            0.0,
            self._last_request_at + self.min_interval - now
        )
        if wait_time:
            LOGGER.debug(
                'Waiting %.2fs before the next ComicVine API request',
                wait_time
            )
            await sleep(wait_time)

        self._last_request_at = monotonic()

    def release(self) -> None:
        self._lock.release()

    def cooldown_remaining(self) -> float:
        """Seconds until ComicVine requests are allowed again after a rate
        limit, or 0 when they are allowed now."""
        return max(0.0, self._blocked_until - monotonic())

    def mark_rate_limited(self,
    retry_after: Union[float,
     None] = None) -> float:
        cooldown = retry_after if retry_after is not None else self.cooldown
        cooldown = max(1.0, cooldown)
        self._blocked_until = max(
            self._blocked_until,
            monotonic() + cooldown
        )
        return cooldown


_cv_request_gate = _ComicVineRequestGate()


def comicvine_cooldown_remaining() -> float:
    """Seconds left in the current ComicVine rate-limit cooldown, or 0."""
    return _cv_request_gate.cooldown_remaining()


class _VolumeSearchCache:
    """Remember recent search results, so that repeating a search, going back
    to one, or adding a volume from one doesn't request the same data again.
    Thread-safe, as searches run in different threads of the web server.
    """

    def __init__(self, max_age: float = 3600.0, max_searches: int = 64) -> None:
        self.max_age = max_age
        self.max_searches = max_searches
        self._lock = Lock()
        self._searches: OrderedDict[
            str, Tuple[float, List[VolumeMetadata]]
        ] = OrderedDict()

    def get(self, key: str) -> Union[List[VolumeMetadata], None]:
        """Get the results of a recent search.

        Args:
            key (str): The search.

        Returns:
            Union[List[VolumeMetadata], None]: A copy of the results, or `None`
                if the search isn't done recently.
        """
        with self._lock:
            entry = self._searches.get(key)
            if entry is None or monotonic() - entry[0] > self.max_age:
                return None
            self._searches.move_to_end(key)
            return [volume.copy() for volume in entry[1]]

    def get_volume(self, cv_id: int) -> Union[VolumeMetadata, None]:
        """Get a volume that was recently in any of the search results.

        Args:
            cv_id (int): The CV ID of the volume.

        Returns:
            Union[VolumeMetadata, None]: A copy of the volume, if found.
        """
        now = monotonic()
        with self._lock:
            for stored_at, volumes in reversed(self._searches.values()):
                if now - stored_at > self.max_age:
                    continue
                for volume in volumes:
                    if volume['comicvine_id'] == cv_id:
                        return volume.copy()
        return None

    def store(self, key: str, volumes: List[VolumeMetadata]) -> None:
        with self._lock:
            self._searches[key] = (
                monotonic(), [volume.copy() for volume in volumes]
            )
            self._searches.move_to_end(key)
            while len(self._searches) > self.max_searches:
                self._searches.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._searches.clear()


_volume_search_cache = _VolumeSearchCache()


def _clean_description(description: str, short: bool = False) -> str:
    """Reduce the size of the volume/issue description (written in html) to only
    essential information. Removes images, lists (e.g. of authors), and fixes
    links that have a relative URL.

    Args:
        description (str): The description to clean.
        short (bool, optional): Only remove images and fix links.
            Defaults to False.

    Returns:
        str: The cleaned description.
    """
    if not description:
        return description

    soup = BeautifulSoup(description, 'html.parser')

    # Remove images
    for el in soup.find_all(["figure", "img"]):
        el.decompose()

    # Remove practically empty paragraphs
    for el in soup.find_all(["p"]):
        if not el.text.lstrip('.').strip():
            el.decompose()

    if not short:
        # Remove everything after the first title with list
        removed_elements = []
        for el in soup:
            if not isinstance(el, Tag):
                continue

            elif el.name is None:
                continue

            elif (
                removed_elements
                or el.name in headers
            ):
                removed_elements.append(el)

            elif el.name in lists:
                removed_elements.append(el)
                prev_sib = el.previous_sibling
                if (
                    prev_sib is not None
                    and prev_sib.text.endswith(':')
                ):
                    removed_elements.append(prev_sib)

            elif el.name == 'p':
                children = list(getattr(el, 'children', []))
                if (
                    1 <= len(children) <= 2
                    and children[0].name in ('b', 'i', 'strong')
                ):
                    removed_elements.append(el)

        for el in removed_elements:
            if isinstance(el, Tag):
                el.decompose()

    # Fix links
    for link in soup.find_all('a'):
        link: Tag
        link.attrs = {
            k: v
            for k, v in link.attrs.items()
            if not k.startswith('data-')
        }
        link['target'] = '_blank'
        href: str = first_of_range(link.attrs.get('href', ''))
        href = href.lstrip('.').lstrip('/')
        link['href'] = href
        if href and not href.startswith('http'):
            link['href'] = (
                Constants.CV_SITE_URL + '/' + href
            )

    result = str(soup)
    return result


def _normalise_metadata_text(value: str) -> str:
    """Normalise a short ComicVine metadata label, including whitespace.

    ComicVine occasionally returns titles with repeated spaces (for example
    ``Lady Death:  Extinction Express``). Those values are later used for
    volume names and generated folder paths, where the extra whitespace can
    make the database path differ from an otherwise-equivalent on-disk name.
    Collapse every run of whitespace after the normal character normalisation
    so titles, aliases, publishers and issue titles remain stable.
    """
    return ' '.join(normalise_string(value).split())


def _get_comicvine_volume_number(
    comicvine_id: int,
    deck: Union[str, None]
) -> int:
    """Return a volume number from a verified ID override or ComicVine deck."""
    override = _comicvine_volume_number_overrides.get(comicvine_id)
    if override is not None:
        return override

    volume_result = volume_regex.search(deck or '')
    if volume_result:
        volume_number = force_range(extract_volume_number(
            volume_result.group(1)
        ))[0]
        if volume_number is not None:
            return volume_number

    return 1


class ComicVine:
    search_page_size = 100
    "The most results that ComicVine returns for one request"

    volume_field_list = ','.join((
        'aliases',
        'count_of_issues',
        'deck',
        'description',
        'id',
        'image',
        'name',
        'publisher',
        'site_detail_url',
        'start_year'
    ))
    issue_field_list = ','.join((
        'id',
        'issue_number',
        'name',
        'cover_date',
        'store_date',
        'description',
        'volume'
    ))

    def __init__(self, comicvine_api_key: Union[str, None] = None) -> None:
        """Start interacting with ComicVine.

        Args:
            comicvine_api_key (Union[str, None], optional): Instead of using the
                CV API key set in the settings, use the supplied one.
                Defaults to None.

        Raises:
            InvalidComicVineApiKey: No ComicVine API key is set in the settings
                and no key is given.
        """
        settings = Settings().get_settings()

        self.date_type = settings.date_type.value
        api_key = comicvine_api_key or settings.comicvine_api_key
        if not api_key:
            raise InvalidComicVineApiKey

        self.ssn = Session()
        self._params = {'format': 'json', 'api_key': api_key}
        self.ssn.params.update(self._params) # type: ignore
        return

    async def __call_api(
        self,
        session: AsyncSession,
        url_path: str,
        params: Union[Dict[str, Any], None] = None,
        default: Union[T, None] = None
    ) -> Union[Dict[str, Any], T]:
        """Make an API call asynchronously (with error handling).

        ComicVine applies both hourly resource quotas and velocity limiting.
        Every metadata call therefore passes through a process-wide gate that
        serializes requests and spaces their start times. If ComicVine returns
        HTTP 420 (or API status 107), the gate enters a cooldown so queued calls
        fail locally instead of continuing to hit ComicVine.

        Args:
            session (AsyncSession): The session to make the request with.

            url_path (str): The API endpoint to make the call to.
                For example: '/volumes'.

            params (Dict[str, Any], optional): The URL parameters that should go
                with the request. The standard parameters (api_key and format)
                are already included.
                Defaults to {}.

            default (Union[T, None], optional): Return given value in case of
                exception, instead of raising exception.
                Defaults to None.

        Raises:
            CVRateLimitReached: The rate limit for this endpoint has been
                reached, and no `default` was supplied.
            CVUnreachable: ComicVine couldn't be reached, and no `default` was
                supplied. Is a CVRateLimitReached too.
            InvalidComicVineApiKey: The API key is not valid.
            VolumeNotMatched: The ID doesn't map to any volume.

        Returns:
            Union[Dict[str, Any], T]: The raw API response or the value of
                `default` on error.
        """
        url_path = force_suffix('/' + url_path.lstrip('/'), '/')
        gate_acquired = False

        try:
            await _cv_request_gate.acquire()
            gate_acquired = True

            response = await session.get(
                Constants.CV_API_URL + url_path,
                params={**self._params, **(params or {})}
            )

            if response.status == 420:
                retry_after = response.headers.get('Retry-After')
                try:
                    retry_after_seconds = float(retry_after)
                except (TypeError, ValueError):
                    retry_after_seconds = None

                cooldown = _cv_request_gate.mark_rate_limited(
                    retry_after_seconds
                )
                LOGGER.warning(
                    'ComicVine rate limit reached; pausing API requests for '
                    '%.0f seconds',
                    cooldown
                )
                raise CVRateLimitReached

            result: Dict[str, Any] = await response.json()

            if result['status_code'] == 107:
                cooldown = _cv_request_gate.mark_rate_limited()
                LOGGER.warning(
                    'ComicVine rate limit reached; pausing API requests for '
                    '%.0f seconds',
                    cooldown
                )
                raise CVRateLimitReached
            elif result['status_code'] == 101:
                raise VolumeNotMatched
            elif result['status_code'] == 100:
                raise InvalidComicVineApiKey

            return result

        except CVRateLimitReached:
            if default is not None:
                return default
            raise

        except (ClientError, ContentTypeError, JSONDecodeError):
            if default is not None:
                return default
            raise CVUnreachable

        finally:
            if gate_acquired:
                _cv_request_gate.release()

    def __format_volume_output(
        self,
        volume_data: Dict[str, Any]
    ) -> VolumeMetadata:
        """Format the API output containing the metadata of a volume.

        Args:
            volume_data (Dict[str, Any]): The API output.

        Returns:
            VolumeMetadata: The formatted data.
        """
        volume_number = _get_comicvine_volume_number(
            int(volume_data['id']),
            volume_data['deck']
        )

        # Determine description
        description = _clean_description(volume_data['description'])

        publisher = (
            volume_data.get('publisher') or {}
        ).get('name')
        if publisher:
            publisher = _normalise_metadata_text(publisher)

        # Determine translation value
        translated = is_foreign_edition(
            publisher, volume_data.get('deck'), description
        )

        result: VolumeMetadata = {
            'comicvine_id': int(volume_data['id']),
            'title': _normalise_metadata_text(volume_data['name'] or ''),
            'year': normalise_year(volume_data.get('start_year', '')),
            'volume_number': volume_number,
            'cover_link': (volume_data.get('image') or {}).get('small_url', ''),
            'cover': None,
            'description': description,
            'site_url': volume_data['site_detail_url'],

            'aliases': [
                _normalise_metadata_text(a)
                for a in (volume_data.get('aliases') or '').split('\r\n')
                if a.strip()
            ],

            'publisher': publisher,

            'issue_count': int(volume_data['count_of_issues']),

            'translated': translated,
            'already_added': None, # Only used when searching
            'match': None, # Only used when searching
            'issues': None # Only used for certain fetches
        }

        return result

    def __format_issue_output(
        self,
        issue_data: Dict[str, Any]
    ) -> IssueMetadata:
        """Format the API output containing the metadata of the issue.

        Args:
            issue_data (Dict[str, Any]): The API output.

        Returns:
            IssueMetadata: The formatted data.
        """
        calculated_issue_number = force_range(extract_issue_number(
            issue_data['issue_number']
        ))[0]
        if calculated_issue_number is None:
            calculated_issue_number = 0.0

        result: IssueMetadata = {
            'comicvine_id': int(issue_data['id']),
            'volume_id': int(issue_data['volume']['id']),
            'issue_number': issue_data['issue_number'].replace('/', '-').strip(),
            'calculated_issue_number': calculated_issue_number,
            'title': _normalise_metadata_text(issue_data['name'] or '') or None,
            'date': issue_data[self.date_type] or None,
            'description': _clean_description(
                issue_data['description'],
                short=True
            )
        }

        return result

    def __mark_already_added(
        self,
        formatted_results: List[VolumeMetadata]
    ) -> List[VolumeMetadata]:
        """Note for each search result if it's in the library.

        Args:
            formatted_results (List[VolumeMetadata]): The search results.

        Returns:
            List[VolumeMetadata]: The same search results.
        """
        cursor = get_db()

        volume_ids: Dict[int, int] = dict(cursor.execute(f"""
            SELECT comicvine_id, id
            FROM volumes
            WHERE comicvine_id IN ({','.join('?' for _ in formatted_results)});
            """,
            tuple(r["comicvine_id"] for r in formatted_results)
        ))

        for r in formatted_results:
            r['already_added'] = volume_ids.get(r["comicvine_id"])

        LOGGER.debug('Found %d volumes', len(formatted_results))
        return formatted_results

    async def __sleep_iter(
        self,
        iterable: Iterable[T],
        batch_size: int
    ) -> AsyncGenerator[T, None]:
        """Iterate over the given iterable, but sleep in between. The duration
        is based on how large the batch is that each iteration is yielded. Acts
        as a cooldown between batches of requests to the API.

        Args:
            iterable (Iterable[T]): The batches to iterate over and yield.
            batch_size (int): The size of each batch.

        Yields:
            AsyncGenerator[T, None]: The batch, with a sleep done before if
                required.
        """
        batch_brake_time = Constants.CV_BRAKE_TIME * batch_size
        for index, batch in enumerate(iterable):
            if index:
                LOGGER.debug(
                    "Waiting %ss to keep the CV rate limit happy",
                    batch_brake_time
                )
                await sleep(batch_brake_time)

            yield batch
        return

    def test_key(self) -> bool:
        """Test if the API key works.

        Returns:
            bool: Whether the key works.
        """
        async def _test_key():
            try:
                async with AsyncSession() as session:
                    # Simply make a call to any endpoint to check. This endpoint
                    # isn't used by Kapowarr so by using it now we don't
                    # unnecessarily get closer to the rate limit of
                    # important endpoints.
                    await self.__call_api(
                        session,
                        '/publisher/4010-31',
                        {'field_list': 'id'}
                    )

            except (CVRateLimitReached, InvalidComicVineApiKey):
                return False

            return True

        return run(_test_key())

    async def fetch_volume(self, cv_id: Union[str, int]) -> VolumeMetadata:
        """Get the metadata of a volume, including its issues.

        Args:
            cv_id (Union[str, int]): The CV ID of the volume.

        Raises:
            VolumeNotMatched: The ID doesn't map to any volume.
            CVRateLimitReached: The ComicVine rate limit is reached.
            InvalidComicVineApiKey: The API key is not valid.

        Returns:
            VolumeMetadata: The metadata of the volume, including issues.
        """
        try:
            cv_id = to_full_string_cv_id((cv_id,))[0]
        except ValueError:
            raise VolumeNotMatched

        LOGGER.debug(f'Fetching volume data for {cv_id}')

        async with AsyncSession() as session:
            # A volume that is added from the search results is already known
            volume_info = _volume_search_cache.get_volume(
                to_number_cv_id((cv_id,))[0]
            )
            if volume_info is None:
                result = await self.__call_api(
                    session,
                    f'/volume/{cv_id}',
                    {'field_list': self.volume_field_list}
                )
                volume_info = self.__format_volume_output(result['results'])

            volume_info['issues'] = await self.fetch_issues((cv_id,))
            if volume_info['issue_count'] and not volume_info['issues']:
                # fetch_issues returns what it has when the limit is reached
                raise CVRateLimitReached

            LOGGER.debug('Fetching volume data result: %s', volume_info)

            volume_info['cover'] = await session.get_content(
                volume_info['cover_link'],
                quiet_fail=True
            ) or None

            return volume_info

    async def fetch_volumes(
        self,
        cv_ids: Sequence[Union[str, int]],
        known_cover_links: Union[Mapping[int, str], None] = None
    ) -> List[VolumeMetadata]:
        """Get the metadata of the volumes, without their issues.

        Args:
            cv_ids (Sequence[Union[str, int]]): The CV IDs of the volumes.

            known_cover_links (Union[Mapping[int, str], None], optional):
                The CV ID of volumes mapped to the link of the cover that is
                already stored. Covers that still have that link aren't
                downloaded again, and get `None` as their cover.
                Defaults to None.

        Raises:
            VolumeNotMatched: An ID doesn't map to any volume.
            InvalidComicVineApiKey: The API key is not valid.

        Returns:
            List[VolumeMetadata]: The metadata of the volumes, without issues.
                The list of volumes could be incomplete if the rate limit was
                reached.
        """
        try:
            formatted_cv_ids = to_string_cv_id(cv_ids)
        except ValueError:
            raise VolumeNotMatched

        LOGGER.debug(f'Fetching volume data for {formatted_cv_ids}')

        # Each request to CV can return 100 volumes. Batches are still assembled
        # concurrently here, but __call_api serializes the actual metadata
        # requests process-wide. Cover downloads below remain concurrent.
        volume_infos = []
        async with AsyncSession() as session:
            async for request_batch in self.__sleep_iter(
                batched(formatted_cv_ids, 1000), 10
            ):
                tasks = (
                    self.__call_api(
                        session,
                        '/volumes',
                        {
                            'field_list': self.volume_field_list,
                            'filter': f'id:{"|".join(id_batch)}'
                        },
                        {'results': []}
                    )
                    for id_batch in batched(request_batch, 100)
                )
                responses = await gather(*tasks)

                # Format volume responses and prep cover requests
                batch_volumes: List[VolumeMetadata] = [
                    self.__format_volume_output(result)
                    for batch in responses
                    for result in batch['results']
                ]
                known = known_cover_links or {}
                cover_map: Dict[int, Any] = {
                    volume['comicvine_id']: session.get_content(
                        volume['cover_link'],
                        quiet_fail=True
                    )
                    for volume in batch_volumes
                    if known.get(volume['comicvine_id']) != volume['cover_link']
                }

                # Fetch covers and add them to the volume info
                cover_responses = dict(zip(
                    cover_map.keys(),
                    await gather(*cover_map.values())
                ))
                for volume in batch_volumes:
                    volume['cover'] = cover_responses.get(
                        volume['comicvine_id']
                    ) or None

                volume_infos.extend(batch_volumes)

            return volume_infos

    async def fetch_issues(
        self,
        cv_ids: Sequence[Union[str, int]]
    ) -> List[IssueMetadata]:
        """Get the metadata of the issues of volumes.

        Args:
            cv_ids (Sequence[Union[str, int]]): The CV IDs of the volumes.

        Raises:
            VolumeNotMatched: An ID doesn't map to any volume.
            InvalidComicVineApiKey: The API key is not valid.

        Returns:
            List[IssueMetadata]: The metadata of all the issues inside the
                volumes. The list of issues could be incomplete if the rate
                limit was reached.
        """
        try:
            formatted_cv_ids = to_string_cv_id(cv_ids)
        except ValueError:
            raise VolumeNotMatched

        LOGGER.debug(f'Fetching issue data for volumes {formatted_cv_ids}')

        issue_infos = []
        async with AsyncSession() as session:
            for id_batch in batched(formatted_cv_ids, 50):
                batch_filter = "|".join(id_batch)
                try:
                    results = await self.__call_api(
                        session,
                        '/issues',
                        {
                            'field_list': self.issue_field_list,
                            'filter': f'volume:{batch_filter}'
                        }
                    )

                except CVRateLimitReached:
                    break

                issue_infos.extend((
                    self.__format_issue_output(r)
                    for r in results['results']
                ))

                if results['number_of_total_results'] > 100:

                    async for offset_batch in self.__sleep_iter(batched(
                        range(100, results['number_of_total_results'], 100), 10
                    ), 10):

                        tasks = (
                            self.__call_api(
                                session,
                                '/issues',
                                {
                                    'field_list': self.issue_field_list,
                                    'filter': f'volume:{batch_filter}',
                                    'offset': offset
                                },
                                {'results': []}
                            )
                            for offset in offset_batch
                        )
                        responses = await gather(*tasks)

                        for batch in responses:
                            issue_infos.extend((
                                self.__format_issue_output(r)
                                for r in batch['results']
                            ))

            return issue_infos

    async def __request_volumes(
        self,
        url_path: str,
        params: Dict[str, Any]
    ) -> List[VolumeMetadata]:
        """Request volumes, unless the same request was done recently.

        Args:
            url_path (str): The API endpoint to make the call to.
            params (Dict[str, Any]): The parameters, besides the fields.

        Raises:
            CVRateLimitReached: The rate limit is reached.
            InvalidComicVineApiKey: The API key is not valid.
            VolumeNotMatched: The ID doesn't map to any volume.

        Returns:
            List[VolumeMetadata]: The volumes.
        """
        cache_key = '\0'.join((
            url_path, *(f'{k}={v}' for k, v in params.items())
        ))
        volumes = _volume_search_cache.get(cache_key)
        if volumes is not None:
            return volumes

        async with AsyncSession() as session:
            response = await self.__call_api(
                session,
                url_path,
                {**params, 'field_list': self.volume_field_list}
            )

        results = response['results']
        if isinstance(results, dict):
            results = [results]

        volumes = [self.__format_volume_output(r) for r in results or []]
        _volume_search_cache.store(cache_key, volumes)
        return volumes

    async def __search_volume(self, query: str) -> List[VolumeMetadata]:
        try:
            cv_id = to_full_string_cv_id((query,))[0]
        except ValueError:
            return []

        volume = _volume_search_cache.get_volume(to_number_cv_id((cv_id,))[0])
        if volume is not None:
            return [volume]
        return await self.__request_volumes(f'/volume/{cv_id}', {})

    async def __search_query(
        self,
        query: str,
        page: int = 1
    ) -> List[VolumeMetadata]:
        return await self.__request_volumes(
            '/search',
            {
                'query': ' '.join(query.lower().split()),
                'resources': 'volume',
                'limit': self.search_page_size,
                # This endpoint ignores 'offset'
                'page': page
            }
        )

    async def __search_names(self, name_part: str) -> List[VolumeMetadata]:
        """Search for volumes of which the name contains the text, also inside
        a word. For words with a typo, as the normal search needs whole words.

        Args:
            name_part (str): The letters and digits that the name contains.

        Returns:
            List[VolumeMetadata]: The volumes, with the ones that are on
                ComicVine the longest first. That can't be changed, as the
                endpoint ignores sorting on year or issue count.
        """
        return await self.__request_volumes(
            '/volumes',
            {
                'filter': f'name:{name_part}',
                'limit': self.search_page_size
            }
        )

    async def search_volumes(
        self,
        query: str,
        allow_rate_limit_reached: bool = False
    ) -> List[VolumeMetadata]:
        """Search for volumes with one request, in the order of ComicVine. Use
        `find_volumes()` for what a user typed.

        Args:
            query (str): The query to use when searching.
            allow_rate_limit_reached (bool, optional): Instead of a
                CVRateLimitReached exception being thrown, return an empty list.
                Defaults to False.

        Raises:
            CVRateLimitReached: The rate limit for this endpoint has been reached.
            InvalidComicVineApiKey: The API key is not valid.

        Returns:
            List[VolumeMetadata]: The search results.
        """
        LOGGER.debug(f'Searching for volumes with the query {query}')

        try:
            cv_id = extract_cv_volume_id(query)
            if cv_id is not None:
                results = await self.__search_volume(cv_id)
            else:
                results = await self.__search_query(query)

        except VolumeNotMatched:
            return []

        except CVRateLimitReached:
            if allow_rate_limit_reached:
                return []
            raise

        if not results:
            return []

        return self.__mark_already_added(results)

    async def find_volumes(self, query: str) -> List[VolumeMetadata]:
        """Search for volumes with a query that a user typed. The query can
        have a year, volume number, issue number and publisher in it. Results
        are sorted by how well they fit. More than one request is only made if
        the first one doesn't find what is searched for.

        Args:
            query (str): The query.

        Raises:
            CVRateLimitReached: The rate limit for this endpoint has been reached.
            InvalidComicVineApiKey: The API key is not valid.

        Returns:
            List[VolumeMetadata]: The search results, best one first.
        """
        if not query.strip():
            return []

        if extract_cv_volume_id(query) is not None:
            return [
                {**volume, 'match': VolumeMatch.EXACT.value}
                for volume in await self.search_volumes(query)
            ]

        parsed_query = parse_volume_query(query)
        LOGGER.debug('Searching for volumes with %s', parsed_query)

        found: Dict[int, VolumeMetadata] = {}
        ranked: List[VolumeMetadata] = []

        def add_results(volumes: List[VolumeMetadata]) -> None:
            nonlocal ranked
            for volume in volumes:
                found.setdefault(volume['comicvine_id'], volume)
            ranked = rank_volumes(parsed_query, list(found.values()))
            return

        def has_match(*matches: VolumeMatch) -> bool:
            return any(volume['match'] in matches for volume in ranked)

        first_page = await self.__search_query(parsed_query.title)
        add_results(first_page)

        try:
            other_title = (
                expand_abbreviation(parsed_query.title)
                or separate_joined_words(parsed_query.title)
            )
            other_title_is_good = False
            if other_title != parsed_query.title:
                add_results(await self.__search_query(other_title))
                other_title_is_good = has_good_title(parsed_query, ranked)

            if parsed_query.full_title and not any(
                volume['match'] == VolumeMatch.EXACT.value
                and volume['year'] == parsed_query.year
                for volume in ranked
            ):
                # The year could be part of the title ("Wonder Woman 1984")
                add_results(await self.__search_query(parsed_query.full_title))

            misspelled_word = get_misspelled_word(
                parsed_query.title, list(found.values())
            )
            if has_match(VolumeMatch.EXACT) or other_title_is_good:
                pass

            elif misspelled_word:
                # The typo is in one half of the word, so the other half finds
                # the title
                length = max(
                    4 if len(misspelled_word) > 5 else 3,
                    len(misspelled_word) // 2
                )
                add_results(await self.__search_names(
                    misspelled_word[:length]
                ))
                if not has_good_title(parsed_query, ranked):
                    add_results(await self.__search_names(
                        misspelled_word[-length:]
                    ))

            elif (
                len(parsed_query.title.split()) == 2
                and not has_good_title(parsed_query, ranked)
            ):
                # It could be one word ("Dare Devil")
                add_results(await self.__search_query(
                    ''.join(parsed_query.title.split())
                ))

            elif len(first_page) >= self.search_page_size:
                # Foreign editions can fill the first page ("Hellboy")
                add_results(await self.__search_query(
                    parsed_query.title, page=2
                ))

        except CVRateLimitReached:
            if not has_match(
                VolumeMatch.EXACT, VolumeMatch.CLOSE, VolumeMatch.FOREIGN
            ):
                raise
            # Showing what was found so far is better than showing nothing

        if not ranked:
            return []

        return self.__mark_already_added(
            put_series_parts_first(parsed_query, ranked)
        )

    async def filenames_to_cvs(
        self,
        file_groups: Dict[int, Dict[str, FilenameData]],
        only_english: bool,
        on_search: Union[Callable[[int, int, str], None], None] = None
    ) -> Dict[int, Dict[str, Any]]:
        """Match groups of filenames to CV volumes.

        Args:
            file_groups (Dict[int, Dict[str, FilenameData]]): The file groups.
                Is a mapping from group number to a mapping of filename to
                filename data for all files in that group.
            only_english (bool): Only match to english volumes.
            on_search (Callable[[int, int, str], None], optional): Called
                before the first search and after every finished one, with the
                number of finished searches, the number of searches in total
                and the title that just finished (empty before the first).
                Defaults to None.

        Returns:
            Dict[int, Dict[str, Any]]: A mapping from the group number to its CV
                match.
        """
        # All files in a group share a series title. Searching is done by series
        # title, so search for every title/group instead of for every file.
        titles_to_groups: Dict[str, List[int]] = {}
        for group_numbers, file_group in file_groups.items():
            series_name = next(iter(file_group.values()))['series'].lower()
            titles_to_groups.setdefault(series_name, []).append(group_numbers)

        # Search for each title in batches. The process-wide API gate keeps the
        # gathered searches serial and stops queued calls after a rate limit.
        titles_to_results: Dict[str, List[VolumeMetadata]] = {}
        searches_done = 0

        async def search(title: str) -> List[VolumeMetadata]:
            nonlocal searches_done
            result = await self.search_volumes(
                title, allow_rate_limit_reached=True
            )
            searches_done += 1
            if on_search is not None:
                on_search(searches_done, len(titles_to_groups), title)
            return result

        if on_search is not None:
            on_search(0, len(titles_to_groups), '')

        async for title_batch in self.__sleep_iter(
            batched(list(titles_to_groups), 10), 10
        ):
            titles_to_results.update(dict(zip(
                title_batch,
                await gather(*(
                    search(title)
                    for title in title_batch
                ))
            )))

        matches: Dict[int, Dict[str, Any]] = {}
        for title, group_numbers in titles_to_groups.items():
            for group_number in group_numbers:
                result = select_best_volume_result_for_file(
                    file_groups[group_number],
                    titles_to_results[title],
                    only_english=only_english
                )

                if result is None:
                    matches[group_number] = {
                        'id': None,
                        'title': None,
                        'issue_count': None,
                        'link': None
                    }

                else:
                    matches[group_number] = {
                        'id': result['comicvine_id'],
                        'title': f"{result['title']} ({result['year']})",
                        'issue_count': result['issue_count'],
                        'link': result['site_url'],
                        'series_title': result['title'],
                        'year': result['year'],
                        'publisher': result['publisher'],
                        'volume_number': result['volume_number'],
                        'cover_link': result['cover_link']
                    }

        return matches
