# -*- coding: utf-8 -*-

from asyncio import run
from glob import glob
from itertools import chain
from os.path import abspath, basename, dirname, exists, isfile, join, splitext
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, Union

from backend.base.custom_exceptions import (CVRateLimitReached,
                                            InvalidKeyValue,
                                            VolumeAlreadyAdded)
from backend.base.definitions import (CVFileMapping, FileConstants,
                                      FileMatch, FilenameData, MonitorScheme,
                                      SpecialVersion, VolumeData)
from backend.base.file_extraction import extract_filename_data
from backend.base.files import (change_basefolder, common_folder,
                                delete_empty_parent_folders,
                                folder_is_inside_folder,
                                list_files, rename_file)
from backend.base.helpers import (extract_year_from_date,
                                  force_suffix, normalise_string)
from backend.base.logging import LOGGER
from backend.features.library_import_progress import (IMPORT_STEPS,
                                                      SCAN_STEPS,
                                                      library_import_progress)
from backend.implementations.comicinfo import (ComicInfoData,
                                               comicinfo_to_filename_data,
                                               read_comicinfo)
from backend.implementations.comicinfo_cv import match_comicinfo_ids
from backend.implementations.comicvine import (ComicVine,
                                               comicvine_cooldown_remaining)
from backend.implementations.file_matching import scan_files, set_file_matching
from backend.implementations.matching import match_title
from backend.implementations.naming import (generate_volume_folder_name,
                                            mass_rename)
from backend.implementations.root_folders import RootFolders
from backend.implementations.volumes import Library
from backend.internals.db import commit
from backend.internals.db_models import FilesDB


def create_groups(
    files: Dict[str, FilenameData]
) -> Dict[int, Dict[str, FilenameData]]:
    """Group files together that seem like they are for the same volume.

    Args:
        files (Dict[str, FilenameData]): The files in the form of a mapping from
            their filename to their filename data.

    Returns:
        Dict[int, Dict[str, FilenameData]]: A mapping from the group number
            (which doesn't cary any meaning except for identifying the group)
            to the files that are in the group, where the files are in the form
            of a mapping from the filename to their filename data.
    """
    # Keep an immutable representation for fast equality checks. Sorting the
    # items retains dictionary equality semantics even when callers construct
    # equivalent FilenameData mappings in a different insertion order.
    group_mapping: Dict[Tuple[Tuple[str, Any], ...], int] = {}
    groups: Dict[int, Dict[str, FilenameData]] = {}

    for file, file_data in files.items():
        # Collected editions commonly encode their issue as a volume number;
        # group consecutive editions together instead of treating each as a
        # distinct series. Years vary between individual issue filenames.
        comparison_data = dict(file_data)
        comparison_data.pop('year', None)
        if comparison_data.get('issue_number') is None:
            comparison_data['volume_number'] = None
        match_key = tuple(sorted(
            (key, value)
            for key, value in comparison_data.items()
            if key != 'issue_number'
        ))
        group_idx = group_mapping.get(match_key)
        if group_idx is None:
            new_group_number = len(groups) + 1
            groups[new_group_number] = {file: file_data}
            group_mapping[match_key] = new_group_number
        else:
            groups[group_idx][file] = file_data

    LOGGER.debug('File groupings: %s', groups)
    return groups


def _normalised_publisher(value: str) -> str:
    return normalise_string(value).casefold().replace(' ', '')


def _is_panels_path(filepath: str) -> bool:
    """Return whether a path is inside a Panels.app ``.panels`` package.

    Panels packages are application sidecars/bundles, not comic archives for
    Kapowarr to import. Library Import can otherwise discover images inside the
    bundle and promote the bundle itself to an import candidate.
    """
    return any(
        part.casefold().endswith('.panels')
        for part in Path(abspath(filepath)).parts
    )


def _is_managed_volume_file(
    filepath: str,
    managed_volume_folders: Set[str]
) -> bool:
    """Return whether a file already lives in a Kapowarr-managed folder.

    Library Import is for unmanaged media. Files inside an existing volume
    folder belong to Refresh & Scan, even when the exact filepath row in the DB
    is stale because the file was renamed outside Kapowarr.
    """
    return any(
        folder_is_inside_folder(folder, filepath)
        for folder in managed_volume_folders
    )


def _find_existing_volume_match(
    files: Dict[str, FilenameData],
    comicinfo_metadata: Dict[str, ComicInfoData],
    existing_volume_ids: List[int],
    existing_volumes: Optional[Dict[int, VolumeData]] = None
) -> Union[Dict[str, Any], None]:
    """Find a high-confidence match in the existing Kapowarr library.

    Existing volumes are preferred over a new ComicVine search. Direct
    ComicVine IDs embedded in ComicInfo.xml take precedence over fuzzy title
    matching. Otherwise this is intentionally conservative: ambiguous runs
    with the same title remain for ComicVine/manual matching rather than being
    silently assigned.

    `existing_volumes` holds the data of the volumes, loaded once for all
    groups, so that each group doesn't read every volume from the database
    again. Volumes missing from it are read from the database.
    """
    if not files:
        return None

    def volume_data_of(volume_id: int) -> VolumeData:
        if existing_volumes is not None and volume_id in existing_volumes:
            return existing_volumes[volume_id]
        return Library.get_volume(volume_id).vd

    first_file = next(iter(files.values()))
    series = first_file['series']
    candidate_scores: List[Tuple[int, Dict[str, Any]]] = []

    direct_volume_ids = {
        metadata['comicvine_volume_id']
        for filepath, metadata in comicinfo_metadata.items()
        if filepath in files and metadata.get('comicvine_volume_id') is not None
    }
    direct_issue_ids = {
        metadata['comicvine_issue_id']
        for filepath, metadata in comicinfo_metadata.items()
        if filepath in files and metadata.get('comicvine_issue_id') is not None
    }

    # A direct ComicVine reference is stronger than any fuzzy title/year score.
    # If it points to an existing volume, return it immediately. If it doesn't,
    # skip fuzzy existing-library matching so ComicVine can resolve the direct
    # ID in the next stage instead of silently choosing a similarly named run.
    if direct_volume_ids or direct_issue_ids:
        if len(direct_volume_ids) > 1:
            LOGGER.warning(
                'Conflicting ComicVine volume IDs in ComicInfo.xml: %s',
                sorted(direct_volume_ids)
            )
            return None

        direct_volume_id = next(iter(direct_volume_ids), None)
        for volume_id in existing_volume_ids:
            volume_data = volume_data_of(volume_id)

            if direct_volume_id is not None:
                if volume_data.comicvine_id != direct_volume_id:
                    continue
                issues = Library.get_volume(volume_id).get_issues(
                    _skip_files=True
                )
                reason = 'ComicVine volume ID from ComicInfo.xml'

            else:
                issues = Library.get_volume(volume_id).get_issues(
                    _skip_files=True
                )
                volume_issue_ids = {
                    issue.comicvine_id
                    for issue in issues
                }
                if not direct_issue_ids.issubset(volume_issue_ids):
                    continue
                reason = 'ComicVine issue ID from ComicInfo.xml'

            return {
                'id': volume_data.comicvine_id,
                'title': f"{volume_data.title} ({volume_data.year})",
                'issue_count': len(issues),
                'link': volume_data.site_url,
                'already_added': volume_id,
                'match_source': 'comicinfo-id',
                'confidence': 100,
                'match_reason': reason,
                'direct_id': True
            }

        return None

    metadata_publishers = {
        _normalised_publisher(metadata['publisher'])
        for filepath, metadata in comicinfo_metadata.items()
        if filepath in files and metadata.get('publisher')
    }

    for volume_id in existing_volume_ids:
        volume_data = volume_data_of(volume_id)

        reasons = []
        if match_title(series, volume_data.title):
            score = 50
            reasons.append('series title matches')
        elif (
            volume_data.alt_title
            and match_title(series, volume_data.alt_title)
        ):
            score = 45
            reasons.append('alternate series title matches')
        else:
            continue

        series_year = first_file['year']
        if isinstance(series_year, int) and volume_data.year is not None:
            year_delta = abs(series_year - volume_data.year)
            if year_delta == 0:
                score += 15
                reasons.append('series year matches')
            elif year_delta == 1:
                score += 5
                reasons.append('series year is adjacent')
            else:
                score -= 60
                reasons.append('series year conflicts')

        issues = Library.get_volume(volume_id).get_issues(_skip_files=True)
        calculated_numbers = {
            issue.calculated_issue_number
            for issue in issues
        }

        issue_checks = []
        for file_data in files.values():
            issue_number = file_data['issue_number']
            if issue_number is None:
                continue

            if isinstance(issue_number, tuple):
                issue_checks.append(any(
                    issue_number[0] <= number <= issue_number[1]
                    for number in calculated_numbers
                ))
            else:
                issue_checks.append(issue_number in calculated_numbers)

        if issue_checks:
            if all(issue_checks):
                score += 30
                reasons.append('issue numbers exist in volume')
            elif any(issue_checks):
                score += 5
                reasons.append('some issue numbers exist in volume')
            else:
                score -= 50
                reasons.append('issue numbers do not exist in volume')

        volume_number = first_file['volume_number']
        if isinstance(volume_number, int):
            if volume_number == volume_data.volume_number:
                score += 10
                reasons.append('volume number matches')
            else:
                score -= 10

        if metadata_publishers and volume_data.publisher:
            publisher = _normalised_publisher(volume_data.publisher)
            if publisher in metadata_publishers:
                score += 10
                reasons.append('publisher matches')
            else:
                score -= 10

        issue_years = {
            issue.calculated_issue_number: extract_year_from_date(issue.date)
            for issue in issues
        }
        year_score = 0
        for filepath, file_data in files.items():
            metadata = comicinfo_metadata.get(filepath)
            if metadata is None or 'year' not in metadata:
                continue

            issue_number = file_data['issue_number']
            if not isinstance(issue_number, float):
                continue

            database_year = issue_years.get(issue_number)
            if database_year is None:
                continue

            if database_year == metadata['year']:
                year_score += 5
            else:
                year_score -= 5

        year_score = max(-15, min(15, year_score))
        if year_score:
            score += year_score
            reasons.append(
                'issue publication year matches'
                if year_score > 0 else
                'issue publication year conflicts'
            )

        candidate_scores.append((
            score,
            {
                'id': volume_data.comicvine_id,
                'title': f"{volume_data.title} ({volume_data.year})",
                'issue_count': len(issues),
                'link': volume_data.site_url,
                'already_added': volume_id,
                'match_source': 'existing-library',
                'confidence': max(0, min(100, score)),
                'match_reason': ', '.join(reasons)
            }
        ))

    if not candidate_scores:
        return None

    candidate_scores.sort(key=lambda candidate: candidate[0], reverse=True)
    best_score, best_match = candidate_scores[0]
    next_score = candidate_scores[1][0] if len(candidate_scores) > 1 else -100

    if best_score >= 70 and best_score - next_score >= 10:
        return best_match

    return None


def _group_is_already_tracked(
    files: Dict[str, FilenameData],
    comicinfo_metadata: Dict[str, ComicInfoData],
    volume_id: int
) -> bool:
    """Return whether an exact ComicInfo match is already in the DB.

    This is intentionally limited to groups with direct ComicVine
    metadata. It prevents a migrated library from re-offering files
    whose paths changed on disk, while still allowing Library Import
    to add a genuinely new issue to an existing volume.
    """
    metadata = [
        comicinfo_metadata[filepath]
        for filepath in files
        if filepath in comicinfo_metadata
    ]
    if not metadata:
        return False

    direct_issue_ids = {
        item['comicvine_issue_id']
        for item in metadata
        if item.get('comicvine_issue_id') is not None
    }
    direct_volume_ids = {
        item['comicvine_volume_id']
        for item in metadata
        if item.get('comicvine_volume_id') is not None
    }
    if not (direct_issue_ids or direct_volume_ids):
        return False

    issues = Library.get_volume(volume_id).get_issues()
    issues_with_files = [issue for issue in issues if issue.files]

    if direct_issue_ids:
        tracked_issue_ids = {
            issue.comicvine_id
            for issue in issues_with_files
        }
        return direct_issue_ids.issubset(tracked_issue_ids)

    requested_numbers = set()
    for file_data in files.values():
        issue_number = file_data['issue_number']
        if isinstance(issue_number, tuple):
            requested_numbers.update(
                issue.calculated_issue_number
                for issue in issues
                if (
                    issue_number[0]
                    <= issue.calculated_issue_number
                    <= issue_number[1]
                )
            )
        elif issue_number is not None:
            requested_numbers.add(issue_number)

    if requested_numbers:
        tracked_numbers = {
            issue.calculated_issue_number
            for issue in issues_with_files
        }
        return requested_numbers.issubset(tracked_numbers)

    # A directly identified special/collected volume with no issue
    # number is already represented once its primary issue has a file.
    return bool(issues_with_files)


def _preview_import_conflict(
    files: Dict[str, FilenameData],
    existing_volume_id: int
) -> Union[Dict[str, str], None]:
    """Return an import conflict that can be shown before moving files.

    Existing-library imports place unrenamed files directly in the volume
    folder. Never let that operation replace a file that is already there.
    This preflight is only advisory; ``import_library`` repeats the check just
    before every move to protect against files appearing after the preview.
    """
    volume_folder = Library.get_volume(existing_volume_id).vd.folder
    for filepath in files:
        destination = join(volume_folder, basename(filepath))
        if abspath(filepath) != abspath(destination) and exists(destination):
            return {
                'label': 'Already present',
                'message': (
                    'A file with this name is already in the Kapowarr '
                    'volume folder. It will not be imported.'
                ),
                'destination': destination
            }

    return None


def _match_unmatched_comicinfo_files(
    volume_id: int,
    files: List[str]
) -> None:
    """Use embedded issue metadata when the normal file scan could not match.

    A normal automatic scan is always attempted first. Only tagged files that
    remain unmatched are force-linked, so existing filename behavior remains
    unchanged for files that Kapowarr already understands. A direct ComicVine
    issue ID is preferred over the issue number when both are available.
    """
    volume = Library.get_volume(volume_id)
    issues = volume.get_issues()
    matched_filepaths = {
        file['filepath']
        for issue in issues
        for file in issue.files
    }

    forced_matches: List[FileMatch] = []
    for filepath in files:
        if filepath in matched_filepaths:
            continue

        metadata = read_comicinfo(filepath)
        if metadata is None:
            continue

        direct_issue_id = metadata.get('comicvine_issue_id')
        if direct_issue_id is not None:
            matching_issue_ids = [
                issue.id
                for issue in issues
                if issue.comicvine_id == direct_issue_id
            ]
            if matching_issue_ids:
                forced_matches.append({
                    'filepath': filepath,
                    'issue_ids': matching_issue_ids,
                    'general_file': False,
                    'forced_match': True
                })
                continue

        if not metadata.get('issue_number'):
            continue

        file_data = comicinfo_to_filename_data(
            metadata,
            extract_filename_data(filepath)
        )
        issue_number = file_data['issue_number']
        if issue_number is None:
            continue

        if isinstance(issue_number, tuple):
            matching_issue_ids = [
                issue.id
                for issue in issues
                if issue_number[0] <= issue.calculated_issue_number <= issue_number[1]
            ]
        else:
            matching_issue_ids = [
                issue.id
                for issue in issues
                if issue.calculated_issue_number == issue_number
            ]

        if matching_issue_ids:
            forced_matches.append({
                'filepath': filepath,
                'issue_ids': matching_issue_ids,
                'general_file': False,
                'forced_match': True
            })

    if forced_matches:
        LOGGER.info(
            'Using ComicInfo.xml to match %d files in volume %d',
            len(forced_matches), volume_id
        )
        set_file_matching(volume_id, forced_matches)

    return


def preview_volume_folder(
    title: str,
    year: Union[int, None],
    publisher: Union[str, None],
    volume_number: Union[int, None]
) -> str:
    """Return the volume folder, relative to its root folder, that a new
    volume with this metadata would get under the current naming settings.
    """
    return generate_volume_folder_name(VolumeData(
        id=0,
        comicvine_id=0,
        title=title,
        alt_title=title,
        year=year,
        volume_number=volume_number or 1,
        description='',
        site_url='',
        publisher=publisher,
        monitored=False,
        monitor_new_issues=False,
        root_folder=1,
        folder='',
        custom_folder=False,
        special_version=SpecialVersion.NORMAL,
        special_version_locked=False,
        last_cv_fetch=0
    ))


def _relative_to_root_folder(folder: str, root_folders: Set[str]) -> str:
    for root_folder in root_folders:
        if folder_is_inside_folder(root_folder, folder):
            return folder[len(force_suffix(root_folder)):].strip('/\\')
    return folder


def _add_match_previews(
    group_to_cv: Dict[int, Dict[str, Any]],
    group_to_files: Dict[int, Dict[str, FilenameData]],
    comicinfo_metadata: Dict[str, ComicInfoData],
    root_folders: Set[str]
) -> None:
    """Add the publisher, year and destination folder to each match, so the
    import screen can show where files will end up before anything moves.
    """
    for group_number, match in group_to_cv.items():
        if not match.get('id'):
            continue

        if not match.get('publisher'):
            # Cached exact-ID matches don't store the publisher, but the
            # ComicInfo.xml that pointed to the volume usually names it.
            match['publisher'] = next((
                comicinfo_metadata[f]['publisher']
                for f in group_to_files.get(group_number, {})
                if comicinfo_metadata.get(f, {}).get('publisher')
            ), None)

        try:
            volume_id = match.get('already_added')
            if isinstance(volume_id, int):
                volume_data = Library.get_volume(volume_id).vd
                match.setdefault('series_title', volume_data.title)
                match['year'] = volume_data.year
                match['publisher'] = volume_data.publisher
                match['volume_number'] = volume_data.volume_number
                match['destination'] = _relative_to_root_folder(
                    volume_data.folder, root_folders
                )
                match['destination_exists'] = True

            elif match.get('series_title'):
                match['destination'] = preview_volume_folder(
                    match['series_title'],
                    match.get('year'),
                    match.get('publisher'),
                    match.get('volume_number')
                )
                match['destination_exists'] = False

        except Exception:
            LOGGER.debug(
                'Could not preview the destination of %s', match.get('id'),
                exc_info=True
            )

    return


def _plural(count: int, word: str, plural: Optional[str] = None) -> str:
    return f'{count:,} {word if count == 1 else (plural or word + "s")}'


def _display_path(path: str, root_folders: Iterable[str]) -> str:
    """Path relative to its root folder, for showing in progress updates."""
    for root_folder in root_folders:
        prefix = force_suffix(root_folder)
        if path.startswith(prefix):
            return path[len(prefix):]
    return path


def _cooldown_text(seconds: float) -> str:
    minutes = int(seconds // 60) + (1 if seconds % 60 else 0)
    if minutes <= 1:
        return 'in about a minute'
    return f'in about {minutes} minutes'


def propose_library_import(
    folder_filter: Union[str, None] = None,
    limit: int = 20,
    limit_parent_folder: bool = False,
    only_english: bool = True,
    progress_id: Union[str, None] = None
) -> List[Dict[str, Any]]:
    """Get unimported files and suggest a matching ComicVine volume. See
    `_propose_library_import` for the details. Progress is reported to
    `library_import_progress` under `progress_id` while the scan runs.
    """
    library_import_progress.start('scan', SCAN_STEPS, progress_id)
    try:
        result = _propose_library_import(
            folder_filter, limit, limit_parent_folder, only_english
        )
    except Exception as e:
        library_import_progress.finish(error=type(e).__name__)
        raise

    library_import_progress.finish()
    return result


def _propose_library_import(
    folder_filter: Union[str, None] = None,
    limit: int = 20,
    limit_parent_folder: bool = False,
    only_english: bool = True
) -> List[Dict[str, Any]]:
    """Get unimported files and suggest a matching ComicVine volume.

    Embedded ComicInfo.xml metadata is preferred over filename-derived data for
    ZIP/CBZ comics. Existing Kapowarr volumes are checked before ComicVine, and
    filename parsing remains the fallback for untagged files and unsupported
    archive types.

    Files inside folders already managed by Kapowarr are intentionally excluded
    even when their exact DB filepath is stale. Use Refresh & Scan for those
    files. Panels.app ``.panels`` packages are also excluded.

    Args:
        folder_filter (Union[str, None], optional): Only scan the folders that
            match the given value. Can either be a folder or a glob pattern.
            Defaults to None.

        limit (int, optional): The max amount of folders to scan.
            Defaults to 20.

        limit_parent_folder (bool, optional): Base the folder limit on parent
            folder, not folder. Useful if each issue has their own sub-folder.
            Defaults to False.

        only_english (bool, optional): Only match with english releases.
            Defaults to True.

    Raises:
        InvalidKeyValue: The file filter matches to folders outside
            the root folders.

    Returns:
        List[Dict[str, Any]]: The list of files and their matches.
    """
    LOGGER.info('Loading library import')
    progress = library_import_progress

    # Get all files in all root folders (with filter applied if given)
    root_folders = {
        abspath(r)
        for r in RootFolders().get_folder_list()
    }
    progress.begin('find', detail='Listing your root folders')

    if folder_filter:
        scan_folders = set((
            f
            for f in glob(folder_filter, recursive=True)
            if not isfile(f) # Glob pattern could match to a file
        ))
        for f in scan_folders:
            if not any(folder_is_inside_folder(r, f) for r in root_folders):
                # Folder is not inside a root folder
                raise InvalidKeyValue('folder_filter', folder_filter)
    else:
        scan_folders = root_folders.copy()

    folders_listed = 0
    files_listed = 0

    def on_folder(folder: str, found: int) -> None:
        nonlocal folders_listed
        folders_listed += 1
        progress.update(
            'find',
            detail=(
                f'Looked in {_plural(folders_listed, "folder")}, found '
                f'{_plural(files_listed + found, "comic file")}'
            ),
            current=_display_path(folder, root_folders) or folder
        )

    def list_scan_folder(folder: str) -> List[str]:
        nonlocal files_listed
        files = list_files(
            folder, FileConstants.CONTENT_EXTENSIONS, on_folder=on_folder
        )
        files_listed += len(files)
        return files

    # Get imported files
    imported_files = {
        f["filepath"]
        for f in FilesDB.fetch()
    }

    # Filter away imported files, files in managed volume folders, application
    # sidecar packages, and then apply the folder limit.
    folders = set()
    image_folders = set()
    unimported_files: Dict[str, FilenameData] = {}
    metadata_sources: Dict[str, str] = {}
    comicinfo_metadata: Dict[str, ComicInfoData] = {}
    existing_volume_ids: List[int] = []
    existing_volumes: Dict[int, VolumeData] = {}
    managed_volume_folders: Set[str] = set()
    volumes_loaded = False
    comicinfo_sources: Dict[str, int] = {}
    files_checked = 0
    already_imported = 0
    in_series_folders = 0
    hit_folder_limit = False

    def read_fraction() -> Optional[float]:
        # The scan stops at the folder limit, which can come long before the
        # last file. Show whichever is further along.
        if not total_files:
            return None
        if not limit:
            return files_checked / total_files
        return max(files_checked / total_files, len(folders) / limit)

    def read_detail() -> str:
        parts = [
            f'{files_checked:,} of {total_files:,} checked',
            f'{len(unimported_files):,} new'
        ]
        if already_imported:
            parts.append(f'{already_imported:,} already imported')
        if in_series_folders:
            parts.append(
                f'{in_series_folders:,} in managed series folders'
            )
        if comicinfo_metadata:
            cached = comicinfo_sources.get('cache', 0)
            parts.append(
                f'{len(comicinfo_metadata):,} with ComicInfo.xml'
                + (f' ({cached:,} from cache)' if cached else '')
            )
        return ', '.join(parts)

    try:
        all_files = list(chain.from_iterable(
            list_scan_folder(f)
            for f in scan_folders
        ))
        total_files = len(all_files)
        progress.complete(
            'find',
            detail=(
                f'Found {_plural(total_files, "comic file")} in '
                f'{_plural(folders_listed, "folder")}'
            )
        )
        progress.begin(
            'read',
            total=total_files,
            detail=f'0 of {total_files:,} checked',
            eta_basis='fraction' if limit else 'count',
            unit='files'
        )

        for f in all_files:
            files_checked += 1
            if files_checked % 25 == 0 or files_checked == total_files:
                progress.update(
                    'read',
                    done=files_checked,
                    fraction=read_fraction(),
                    detail=read_detail()
                )

            if f in imported_files or _is_panels_path(f):
                already_imported += 1
                continue

            if not volumes_loaded:
                progress.update(
                    'read', current='Loading the series in your library'
                )
                existing_volumes = Library.get_all_volume_data()
                existing_volume_ids = list(existing_volumes)
                managed_volume_folders = {
                    abspath(volume_data.folder)
                    for volume_data in existing_volumes.values()
                    if volume_data.folder
                }
                volumes_loaded = True

            if _is_managed_volume_file(f, managed_volume_folders):
                in_series_folders += 1
                continue

            d = abspath(dirname(f))

            progress.update(
                'read',
                done=files_checked,
                detail=read_detail(),
                current=_display_path(f, root_folders)
            )
            file_data = extract_filename_data(f, prefer_folder_year=True)
            metadata = read_comicinfo(f, comicinfo_sources)
            if metadata is not None:
                file_data = comicinfo_to_filename_data(
                    metadata,
                    file_data,
                    for_library_import=True
                )
                metadata_sources[f] = 'comicinfo'
                comicinfo_metadata[f] = metadata
            else:
                metadata_sources[f] = 'filename'

            if (
                f.endswith(FileConstants.IMAGE_EXTENSIONS)
                and file_data["special_version"] != SpecialVersion.COVER
            ):
                if d in image_folders:
                    continue
                image_folders.add(d)
                d, f = dirname(d), d

            folders.add(
                dirname(d)
                if limit_parent_folder else
                d
            )

            if len(folders) > limit:
                hit_folder_limit = True
                break

            unimported_files[f] = file_data
            progress.update('read', fraction=read_fraction())
    except NotADirectoryError:
        raise InvalidKeyValue('folder_filter', folder_filter)

    read_summary = (
        f'{_plural(len(unimported_files), "new file")} to review'
    )
    if comicinfo_metadata:
        read_summary += (
            f', {len(comicinfo_metadata):,} with ComicInfo.xml'
        )
    if hit_folder_limit:
        read_summary += (
            f'. Stopped at the scan limit of {_plural(limit, "folder")}'
        )
    progress.complete('read', detail=read_summary)

    # Sort by filename
    unimported_files = {
        f: d
        for f, d in sorted(
            unimported_files.items(),
            key=lambda e: basename(e[0])
        )
    }

    group_to_files = create_groups(unimported_files)

    # Prefer matching against volumes already in Kapowarr. This avoids a
    # needless ComicVine search when the user is simply adding more issues to a
    # series that is already managed. Direct ComicInfo IDs are checked inside
    # this stage before fuzzy existing-library scoring.
    group_to_cv: Dict[int, Dict[str, Any]] = {}
    group_conflicts: Dict[int, Dict[str, str]] = {}
    groups_needing_cv: Dict[int, Dict[str, FilenameData]] = {}
    total_groups = len(group_to_files)
    progress.begin(
        'existing',
        total=total_groups,
        unit='series groups',
        detail=f'0 of {_plural(total_groups, "series group")} checked'
    )
    for group_index, (group_number, files) in enumerate(
        group_to_files.items()
    ):
        progress.update(
            'existing',
            done=group_index,
            detail=(
                f'{group_index:,} of {_plural(total_groups, "series group")} '
                f'checked, {len(group_to_cv):,} match a series you have'
            ),
            current=next(iter(files.values()))['series'] or None
        )
        existing_match = _find_existing_volume_match(
            files,
            comicinfo_metadata,
            existing_volume_ids,
            existing_volumes
        )
        if existing_match is not None:
            existing_volume_id = existing_match.get('already_added')
            if (
                existing_match.get('match_source') == 'comicinfo-id'
                and isinstance(existing_volume_id, int)
                and _group_is_already_tracked(
                    files, comicinfo_metadata, existing_volume_id
                )
            ):
                LOGGER.debug(
                    'Marking Library Import group %d as already tracked by '
                    'volume %d',
                    group_number, existing_volume_id
                )
                group_conflicts[group_number] = {
                    'label': 'Already present',
                    'message': (
                        'This ComicInfo.xml issue is already linked to the '
                        'matched Kapowarr volume. It will not be imported.'
                    ),
                    'destination': ''
                }

            elif isinstance(existing_volume_id, int):
                conflict = _preview_import_conflict(files, existing_volume_id)
                if conflict is not None:
                    group_conflicts[group_number] = conflict

            group_to_cv[group_number] = existing_match
        else:
            groups_needing_cv[group_number] = files

    if not total_groups:
        existing_summary = 'Nothing new to check'
    elif not group_to_cv:
        existing_summary = (
            f'None of the {_plural(total_groups, "series group")} match a '
            'series you have'
        )
    else:
        existing_summary = (
            f'{len(group_to_cv):,} of {_plural(total_groups, "series group")} '
            'match a series you have'
        )
    progress.complete('existing', detail=existing_summary)

    if groups_needing_cv:
        comicvine = ComicVine()
        needing = _plural(len(groups_needing_cv), 'series group')
        progress.begin(
            'comicvine',
            detail=f'{needing} need ComicVine. Checking ComicInfo.xml IDs first'
        )

        # The ComicVine step has up to three phases: resolving issue IDs,
        # fetching exact volumes and searching by title. The first two only
        # run for groups with ComicVine IDs in their ComicInfo.xml. Each phase
        # that can run gets an equal part of the bar.
        has_direct_ids = any(
            filepath in comicinfo_metadata and (
                comicinfo_metadata[filepath].get('comicvine_volume_id')
                is not None
                or comicinfo_metadata[filepath].get('comicvine_issue_id')
                is not None
            )
            for files in groups_needing_cv.values()
            for filepath in files
        )
        phases = (
            ['issues', 'volumes', 'search']
            if has_direct_ids else
            ['search']
        )
        phase_offsets = {
            phase: index / len(phases)
            for index, phase in enumerate(phases)
        }
        phase_labels = {
            'issues': 'Resolving issue IDs from ComicInfo.xml: batch',
            'volumes': 'Fetching exact ComicVine volumes:',
            'search': 'Searching ComicVine by title:'
        }
        phase_units = {
            'issues': 'batches of issue IDs',
            'volumes': 'volumes',
            'search': 'titles'
        }

        def on_cv_progress(
            phase: str,
            done: int,
            total: int,
            current: Optional[str] = None,
            current_label: Optional[str] = None
        ) -> None:
            if not total or phase not in phase_offsets:
                return
            progress.update(
                'comicvine',
                done=done,
                total=total,
                unit=phase_units[phase],
                fraction=phase_offsets[phase] + (done / total) / len(phases),
                detail=f'{phase_labels[phase]} {done:,} of {total:,}',
                current=current,
                current_label=current_label
            )

        # Resolve exact IDs before doing any title search. ComicTagger commonly
        # stores a 4000-* issue URL in <Web>; the resolver maps those issue IDs
        # to their parent 4050-* volume and then fetches that exact volume.
        direct_matches = run(match_comicinfo_ids(
            comicvine,
            groups_needing_cv,
            comicinfo_metadata,
            on_progress=on_cv_progress
        ))
        group_to_cv.update(direct_matches)

        groups_needing_search = {
            group_number: files
            for group_number, files in groups_needing_cv.items()
            if group_number not in direct_matches
        }
        searches_needed = 0
        if groups_needing_search:
            # Searches are by lowercased title; show the title as written.
            display_titles = {
                next(iter(files.values()))['series'].lower():
                    next(iter(files.values()))['series']
                for files in groups_needing_search.values()
            }

            def on_search(done: int, total: int, title: str) -> None:
                nonlocal searches_needed
                searches_needed = total
                on_cv_progress(
                    'search', done, total,
                    display_titles.get(title, title) if title else None,
                    'Last searched'
                )

            cv_matches = run(comicvine.filenames_to_cvs(
                groups_needing_search,
                only_english=only_english,
                on_search=on_search
            ))
            for group_number, match in cv_matches.items():
                match['match_source'] = 'comicvine'
                group_to_cv[group_number] = match

        cv_summary = []
        if direct_matches:
            cv_summary.append(
                f'{_plural(len(direct_matches), "series group")} matched '
                'by ComicInfo.xml ID'
            )
        if searches_needed:
            cv_summary.append(
                f'{_plural(searches_needed, "title")} searched'
            )
        progress.complete(
            'comicvine',
            detail=', '.join(cv_summary) or None
        )

        cooldown = comicvine_cooldown_remaining()
        if cooldown:
            progress.notice(
                'ComicVine\'s rate limit was reached during this scan, so '
                'some series could not be looked up and show up as No match. '
                f'Scan again {_cooldown_text(cooldown)} to look them up.'
            )
    else:
        progress.skip(
            'comicvine',
            detail=(
                'Not needed, everything matched locally'
                if total_groups else
                'Not needed'
            )
        )

    progress.begin(
        'preview',
        detail=f'Planning folders for {_plural(total_groups, "series group")}'
    )
    _add_match_previews(
        group_to_cv, group_to_files, comicinfo_metadata, root_folders
    )
    progress.complete(
        'preview',
        detail=f'{_plural(total_groups, "series group")} ready to review'
    )

    # Build result
    result = [
        {
            'filepath': file,
            'file_title': (
                splitext(basename(file))[0]
                if isfile(file) else
                basename(file)
            ),
            'cv': group_to_cv[group_number],
            'group_number': group_number,
            'metadata_source': metadata_sources.get(file, 'filename'),
            'comicinfo': comicinfo_metadata.get(file),
            # A group-level conflict disables every one of its rows in the UI.
            'conflict': group_conflicts.get(group_number)
        }
        for group_number, files in group_to_files.items()
        for file in files
    ]

    return result


def _source_folder_is_shared(
    cv_id: int,
    files: List[str],
    cvid_to_filepath: Dict[int, List[str]]
) -> bool:
    """Return whether this import source also contains another matched volume.

    Library Import normally keeps an existing folder as the new volume folder
    when the user chooses plain Import. That is correct for a dedicated series
    folder, but not for an inbox/staging folder containing multiple series. If
    two selected ComicVine volumes share the same source tree, each volume must
    get its own generated Kapowarr folder and only its own files may be moved
    there.
    """
    source_folder = common_folder(files)

    return any(
        other_cv_id != cv_id
        and any(
            folder_is_inside_folder(source_folder, other_file)
            for other_file in other_files
        )
        for other_cv_id, other_files in cvid_to_filepath.items()
    )


def import_library(
    matches: List[CVFileMapping],
    rename_files: bool = False,
    summary: Union[List[Dict[str, Any]], None] = None,
    progress_id: Union[str, None] = None
) -> List[Dict[str, str]]:
    """Add volume to library and import linked files. See `_import_library`
    for the details. Progress is reported to `library_import_progress` under
    `progress_id` while the import runs.
    """
    library_import_progress.start('import', IMPORT_STEPS, progress_id)
    try:
        conflicts = _import_library(matches, rename_files, summary)
    except Exception as e:
        library_import_progress.finish(error=type(e).__name__)
        raise

    library_import_progress.finish()
    return conflicts


def _import_library(
    matches: List[CVFileMapping],
    rename_files: bool = False,
    summary: Union[List[Dict[str, Any]], None] = None
) -> List[Dict[str, str]]:
    """Add volume to library and import linked files.

    Args:
        matches (List[CVFileMapping]): List of file mappings.

        rename_files (bool, optional): Trigger a rename after importing files.
            Defaults to False.

        summary (Union[List[Dict[str, Any]], None], optional): When given, an
            entry is appended for every volume that received files: its ID,
            title, folder (relative to its root folder), the number of files
            and whether the volume was newly added.
            Defaults to None.

    Returns:
        Files that were not imported because their target path already exists.
        The caller can show these to the user instead of silently replacing
        existing library content.
    """
    LOGGER.info('Starting library import')
    conflicts: List[Dict[str, str]] = []

    cvid_to_filepath: Dict[int, List[str]] = {}
    cvid_to_title: Dict[int, str] = {}
    for m in matches:
        cvid_to_filepath.setdefault(m['id'], []).append(m['filepath'])
        title = m.get('title')
        if isinstance(title, str) and title.strip():
            cvid_to_title.setdefault(m['id'], title.strip()[:200])
    LOGGER.debug(f'id_to_filepath: {cvid_to_filepath}')

    progress = library_import_progress
    total_volumes = len(cvid_to_filepath)
    total_files = sum(len(files) for files in cvid_to_filepath.values())
    files_done = 0
    files_before = 0
    progress.begin(
        'volumes',
        total=total_volumes,
        unit='series',
        detail=(
            f'0 of {_plural(total_volumes, "series", "series")} done, '
            f'{_plural(total_files, "file")} in total'
        )
    )

    def report(index: int, name: str, action: str) -> None:
        progress.update(
            'volumes',
            done=index,
            detail=(
                f'{index:,} of {_plural(total_volumes, "series", "series")} '
                f'done, {files_done:,} of {_plural(total_files, "file")}'
            ),
            current=f'{name}: {action}'
        )

    root_folders = RootFolders().get_all()
    for volume_index, (cv_id, files) in enumerate(cvid_to_filepath.items()):
        files_done = files_before
        files_before += len(files)
        volume_name = (
            cvid_to_title.get(cv_id)
            or f'ComicVine volume 4050-{cv_id}'
        )
        report(volume_index, volume_name, 'adding the series')

        # Find root folder that media is in
        for root_folder in root_folders:
            if folder_is_inside_folder(root_folder.folder, files[0]):
                break
        else:
            continue

        lcf = common_folder(files)
        shared_source_folder = _source_folder_is_shared(
            cv_id,
            files,
            cvid_to_filepath
        )
        source_is_root_folder = (
            force_suffix(lcf) == force_suffix(root_folder.folder)
        )

        volume_already_added = False

        try:
            volume_id = Library.add(
                comicvine_id=cv_id,
                root_folder_id=root_folder.id,
                monitored=False,
                monitor_scheme=MonitorScheme.NONE,
                monitor_new_issues=False,
                volume_folder=(
                    lcf
                    if (
                        not rename_files
                        and not shared_source_folder
                        and not source_is_root_folder
                    ) else
                    None
                )
            )
            commit()

        except VolumeAlreadyAdded as e:
            # The volume that the files are for is already in the library, while
            # the files aren't matched to it. This has two reasons:
            # 1. The files are for an existing volume but in a common folder.
            #    Like some users that download files externally and put them all
            #    in a to-be-imported folder. Their idea is that they use LI to
            #    move and rename the files to the proper volume folder because
            #    they don't want to move it themselves, even though the volume
            #    is already in their library.
            # 2. The files matched to the wrong volume, and the wrong volume
            #    happens to already be in the library.
            # The propability of bullet 1 happening is quite low, so moving the
            # files into the volume folder is worth more to users of bullet 1
            # than it is a bad thing for the users that experience bullet 2. So
            # solution is to move the file to the volume folder of the match,
            # and rename if that was chosen.
            volume_already_added = True
            volume_id = e.volume_id

        except CVRateLimitReached:
            # Hit rate limit so can't add any volumes anymore
            progress.notice(
                'ComicVine\'s rate limit was reached, so the import stopped '
                f'after {_plural(volume_index, "series", "series")}. The rest '
                'stay in the inbox. Try them again '
                f'{_cooldown_text(comicvine_cooldown_remaining() or 60)}.'
            )
            break

        try:
            # Only for the progress text, so it must never stop the import.
            added = Library.get_volume(volume_id).vd
            if getattr(added, 'title', None):
                volume_name = (
                    f'{added.title} ({added.year})'
                    if getattr(added, 'year', None) else
                    added.title
                )
        except Exception:
            pass

        if shared_source_folder or source_is_root_folder:
            LOGGER.info(
                'Import source %s needs a dedicated volume folder; '
                'using a dedicated folder for ComicVine volume %s',
                lcf,
                cv_id
            )

        if (
            rename_files
            or volume_already_added
            or shared_source_folder
            or source_is_root_folder
        ):
            # Move files not already in the volume folder into the volume folder
            vf = Library.get_volume(volume_id).vd.folder

            if volume_already_added or folder_is_inside_folder(vf, lcf):
                file_changes = {
                    f: (
                        join(vf, basename(f))
                        if not folder_is_inside_folder(vf, f) else
                        f
                    )
                    for f in files
                }

            else:
                file_changes = change_basefolder(files, lcf, vf)

            report(volume_index, volume_name, 'moving files')
            safe_file_changes = {}
            for old, new in file_changes.items():
                if old != new and exists(new):
                    LOGGER.warning(
                        'Skipping Library Import file %s because destination '
                        '%s already exists', old, new
                    )
                    conflicts.append({
                        'filepath': old,
                        'destination': new,
                        'message': (
                            'A file with this name is already in the '
                            'Kapowarr volume folder.'
                        )
                    })
                    continue
                safe_file_changes[old] = new

            if not safe_file_changes:
                continue

            for old, new in safe_file_changes.items():
                if old != new:
                    rename_file(old, new)
                    delete_empty_parent_folders(
                        dirname(old), root_folder.folder
                    )

            files = list(safe_file_changes.values())

        report(volume_index, volume_name, 'linking files to issues')
        scan_files(volume_id, filepath_filter=files)
        _match_unmatched_comicinfo_files(volume_id, files)

        if rename_files:
            # Rename the filenames themselves
            report(volume_index, volume_name, 'renaming files')
            mass_rename(volume_id, filepath_filter=files)

        if summary is not None:
            volume_data = Library.get_volume(volume_id).vd
            summary.append({
                'volume_id': volume_id,
                'comicvine_id': cv_id,
                'title': volume_data.title,
                'year': volume_data.year,
                'publisher': volume_data.publisher,
                'folder': _relative_to_root_folder(
                    volume_data.folder, {root_folder.folder}
                ),
                'file_count': len(files),
                'new_volume': not volume_already_added
            })

    return conflicts
