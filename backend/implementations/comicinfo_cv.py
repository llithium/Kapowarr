# -*- coding: utf-8 -*-

"""Resolve direct ComicVine references embedded in ComicInfo.xml."""

from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from backend.base.custom_exceptions import CVRateLimitReached
from backend.base.definitions import Constants, FilenameData
from backend.base.helpers import AsyncSession, batched
from backend.base.logging import LOGGER
from backend.implementations.comicinfo import ComicInfoData
from backend.implementations.comicvine import ComicVine
from backend.implementations.library_import_cache import (
    get_cached_cv_volumes, get_cached_issue_volume_ids,
    store_cached_cv_volumes, store_issue_volume_ids)


# Called with a phase ("issues" or "volumes"), the number of ComicVine
# requests finished in that phase and the number it needs in total.
ProgressCallback = Callable[[str, int, int], None]


async def _fetch_issue_volume_ids(
    comicvine: ComicVine,
    issue_ids: Set[int],
    on_progress: Optional[ProgressCallback] = None
) -> Dict[int, int]:
    """Resolve ComicVine issue IDs to their parent volume IDs in batches.

    The mapping is stable, so previously resolved issue IDs are reused from the
    persistent Library Import cache. If a long scan is restarted, only IDs that
    were not reached on the previous run need another ComicVine request.
    """
    if not issue_ids:
        return {}

    result = get_cached_issue_volume_ids(issue_ids)
    missing_issue_ids = set(issue_ids) - set(result)
    if not missing_issue_ids:
        return result

    fetched: Dict[int, int] = {}
    call_api = getattr(comicvine, '_ComicVine__call_api')
    issue_batches = list(batched(sorted(missing_issue_ids), 100))
    if on_progress is not None:
        on_progress('issues', 0, len(issue_batches))

    async with AsyncSession() as session:
        for batch_index, issue_batch in enumerate(issue_batches):
            response = await call_api(
                session,
                '/issues',
                {
                    'field_list': 'id,volume',
                    'filter': 'id:' + '|'.join(map(str, issue_batch))
                },
                {'results': []}
            )

            for issue in response['results']:
                volume = issue.get('volume') or {}
                try:
                    issue_id = int(issue['id'])
                    volume_id = int(volume['id'])
                except (KeyError, TypeError, ValueError):
                    continue

                fetched[issue_id] = volume_id

            if on_progress is not None:
                on_progress('issues', batch_index + 1, len(issue_batches))

    if fetched:
        store_issue_volume_ids(fetched)
        result.update(fetched)

    return result


def _pending_direct_match(
    group_number: int,
    volume_id: int,
    reason: str,
    file_groups: Dict[int, Dict[str, FilenameData]],
    comicinfo_metadata: Dict[str, ComicInfoData]
) -> Dict[str, Any]:
    """Build an exact-ID preview while ComicVine metadata is unavailable.

    A 4050-* ID embedded in ComicInfo.xml is still an exact volume reference.
    Library Import should not turn that into "No automatic match" merely
    because ComicVine is temporarily rate limited. Use local ComicInfo/filename
    metadata for the preview and let a later rescan replace it with the cached
    ComicVine metadata once the API is available again.
    """
    files = file_groups[group_number]
    local_metadata = [
        comicinfo_metadata[filepath]
        for filepath in files
        if filepath in comicinfo_metadata
    ]
    first_file = next(iter(files.values()))

    series = next((
        metadata.get('series')
        for metadata in local_metadata
        if metadata.get('series')
    ), None) or first_file['series']

    year = next((
        metadata.get('year')
        for metadata in local_metadata
        if metadata.get('year') is not None
    ), None)
    if year is None:
        year = first_file['year']

    issue_count = next((
        metadata.get('issue_count')
        for metadata in local_metadata
        if metadata.get('issue_count') is not None
    ), None)

    title = series or f'ComicVine volume 4050-{volume_id}'
    if year is not None:
        title = f'{title} ({year})'

    return {
        'id': volume_id,
        'title': title,
        'issue_count': issue_count,
        'link': f'{Constants.CV_SITE_URL}/volume/4050-{volume_id}/',
        'already_added': None,
        'match_source': 'comicinfo-id-pending',
        'confidence': 100,
        'match_reason': (
            reason + '; exact ID preserved while ComicVine metadata is '
            'temporarily unavailable due to rate limiting. Rescan later to '
            'refresh the metadata.'
        ),
        'direct_id': True,
        'metadata_pending': True
    }


async def match_comicinfo_ids(
    comicvine: ComicVine,
    file_groups: Dict[int, Dict[str, FilenameData]],
    comicinfo_metadata: Dict[str, ComicInfoData],
    on_progress: Optional[ProgressCallback] = None
) -> Dict[int, Dict[str, Any]]:
    """Match import groups using direct ComicVine references from ComicInfo.

    A direct volume ID can be used immediately. ComicTagger commonly stores an
    issue URL such as ``.../4000-934000/`` in ``<Web>`` instead, so issue IDs are
    first resolved to their parent ComicVine volume. A group is only accepted
    when all direct references resolve consistently to one volume; otherwise the
    caller can fall back to Kapowarr's normal title-based matching.

    Exact ComicVine volume metadata is cached for 24 hours so an interrupted or
    repeated Library Import scan can resume without repeating already-completed
    direct-ID lookups. If ComicVine is rate limited after an exact volume ID has
    already been resolved, the exact ID is still returned as a pending match so
    the UI does not falsely report that no automatic match exists.
    """
    direct_groups: Dict[int, Tuple[object, Set[int]]] = {}
    issue_ids_to_resolve: Set[int] = set()

    for group_number, files in file_groups.items():
        volume_ids = {
            metadata['comicvine_volume_id']
            for filepath, metadata in comicinfo_metadata.items()
            if filepath in files
            and metadata.get('comicvine_volume_id') is not None
        }
        issue_ids = {
            metadata['comicvine_issue_id']
            for filepath, metadata in comicinfo_metadata.items()
            if filepath in files
            and metadata.get('comicvine_issue_id') is not None
        }

        if len(volume_ids) > 1:
            LOGGER.warning(
                'Conflicting ComicVine volume IDs in ComicInfo.xml for group %s: %s',
                group_number,
                sorted(volume_ids)
            )
            continue

        volume_id = next(iter(volume_ids), None)
        if volume_id is None and issue_ids:
            issue_ids_to_resolve.update(issue_ids)

        if volume_id is not None or issue_ids:
            direct_groups[group_number] = (volume_id, issue_ids)

    if not direct_groups:
        return {}

    issue_volume_ids = await _fetch_issue_volume_ids(
        comicvine,
        issue_ids_to_resolve,
        on_progress
    )

    resolved_groups: Dict[int, Tuple[int, str]] = {}
    for group_number, (direct_volume_id, issue_ids) in direct_groups.items():
        if isinstance(direct_volume_id, int):
            resolved_groups[group_number] = (
                direct_volume_id,
                'ComicVine volume ID from ComicInfo.xml'
            )
            continue

        if not issue_ids or any(
            issue_id not in issue_volume_ids
            for issue_id in issue_ids
        ):
            continue

        parent_volume_ids = {
            issue_volume_ids[issue_id]
            for issue_id in issue_ids
        }
        if len(parent_volume_ids) != 1:
            LOGGER.warning(
                'ComicInfo issue IDs for group %s resolve to multiple ComicVine volumes: %s',
                group_number,
                sorted(parent_volume_ids)
            )
            continue

        resolved_groups[group_number] = (
            next(iter(parent_volume_ids)),
            'ComicVine issue ID from ComicInfo.xml'
        )

    if not resolved_groups:
        return {}

    unique_volume_ids = sorted({
        volume_id
        for volume_id, _ in resolved_groups.values()
    })

    volume_results = get_cached_cv_volumes(unique_volume_ids)
    missing_volume_ids = [
        volume_id
        for volume_id in unique_volume_ids
        if volume_id not in volume_results
    ]
    rate_limited_volume_ids: Set[int] = set()

    if on_progress is not None:
        on_progress('volumes', 0, len(missing_volume_ids))

    if missing_volume_ids:
        fetched_volume_results: Dict[int, Any] = {}
        for index, volume_id in enumerate(missing_volume_ids):
            if index and on_progress is not None:
                on_progress('volumes', index, len(missing_volume_ids))
            try:
                results = await comicvine.search_volumes(
                    f'4050-{volume_id}'
                )
            except CVRateLimitReached:
                # The request gate already blocks queued follow-up calls. Mark
                # every still-missing exact ID as pending rather than falling
                # through to a title search that cannot succeed during the same
                # cooldown window.
                rate_limited_volume_ids.update(missing_volume_ids[index:])
                break

            fetched_volume_results[volume_id] = next((
                result
                for result in results
                if result['comicvine_id'] == volume_id
            ), None)

        if on_progress is not None:
            on_progress(
                'volumes', len(fetched_volume_results), len(missing_volume_ids)
            )

        fetched_volumes = [
            volume
            for volume in fetched_volume_results.values()
            if volume is not None
        ]
        if fetched_volumes:
            store_cached_cv_volumes(fetched_volumes)

        volume_results.update({
            volume_id: volume
            for volume_id, volume in fetched_volume_results.items()
            if volume is not None
        })

    matches: Dict[int, Dict[str, Any]] = {}
    for group_number, (volume_id, reason) in resolved_groups.items():
        volume = volume_results.get(volume_id)
        if volume is not None:
            matches[group_number] = {
                'id': volume['comicvine_id'],
                'title': f"{volume['title']} ({volume['year']})",
                'issue_count': volume['issue_count'],
                'link': volume['site_url'],
                'already_added': volume.get('already_added'),
                'match_source': 'comicinfo-id',
                'confidence': 100,
                'match_reason': reason,
                'direct_id': True,
                'series_title': volume.get('title'),
                'year': volume.get('year'),
                'publisher': volume.get('publisher'),
                'volume_number': volume.get('volume_number'),
                'cover_link': volume.get('cover_link')
            }
            continue

        if volume_id in rate_limited_volume_ids:
            matches[group_number] = _pending_direct_match(
                group_number,
                volume_id,
                reason,
                file_groups,
                comicinfo_metadata
            )

    return matches
