# -*- coding: utf-8 -*-

"""
Finished downloads can go to a folder to be tagged (e.g. with ComicTagger)
before they're added to the library. While they wait there, the issues they
cover don't have a file in the library yet, so remember them to keep
automatic downloads from grabbing them again.
"""

from os.path import basename, exists, isdir, join, splitext
from shutil import copy2
from time import time
from typing import List, Set, Tuple, Union

from backend.base.files import copy_directory, create_folder, rename_file
from backend.base.helpers import force_range
from backend.base.logging import LOGGER
from backend.internals.db import get_db

AWAITING_DAYS = 30
"""How long an issue counts as waiting to be tagged. After that, it's
probably been dealt with another way and may be downloaded again."""


def _free_path(folder: str, name: str) -> str:
    """Get a path in the folder for the name that isn't taken yet, adding
    ` (2)`, ` (3)`, etc. if needed.
    """
    target = join(folder, name)
    if not exists(target):
        return target

    stem, extension = splitext(name)
    if isdir(target):
        stem, extension = name, ''
    number = 2
    while exists(join(folder, f'{stem} ({number}){extension}')):
        number += 1
    return join(folder, f'{stem} ({number}){extension}')


def place_in_tagging_folder(
    files: List[str],
    folder: str,
    copy: bool = False
) -> List[str]:
    """Move (or copy) downloaded files or folders into the tagging folder.

    Args:
        files (List[str]): The files or folders to place.
        folder (str): The tagging folder.
        copy (bool, optional): Copy instead of move, e.g. for torrents that
            keep seeding.
            Defaults to False.

    Returns:
        List[str]: The new paths.
    """
    create_folder(folder)
    result: List[str] = []
    for source in files:
        if not exists(source):
            continue

        target = _free_path(folder, basename(source.rstrip('/\\')))
        LOGGER.info('Placing download in tagging folder: %s', target)
        if not copy:
            rename_file(source, target)
        elif isdir(source):
            copy_directory(source, target)
        else:
            copy2(source, target)
        result.append(target)

    return result


def mark_awaiting_tagging(
    volume_id: int,
    covered_issues: Union[float, Tuple[float, float], None],
    filepath: str
) -> None:
    """Remember that the issues a download covers are waiting to be tagged.

    Args:
        volume_id (int): The ID of the volume of the download.
        covered_issues (Union[float, Tuple[float, float], None]): The
            calculated issue number(s) the download covers. `None` means the
            whole volume (e.g. a TPB).
        filepath (str): Where the download was placed.
    """
    cursor = get_db()
    if covered_issues is None:
        issue_ids = [
            r[0] for r in cursor.execute(
                "SELECT id FROM issues WHERE volume_id = ?;",
                (volume_id,)
            )
        ]
    else:
        start, end = force_range(covered_issues)
        issue_ids = [
            r[0] for r in cursor.execute(
                """
                SELECT id FROM issues
                WHERE volume_id = ?
                    AND calculated_issue_number BETWEEN ? AND ?;
                """,
                (volume_id, start, end)
            )
        ]

    now = round(time())
    cursor.executemany(
        """
        INSERT INTO issues_awaiting_tagging(issue_id, filepath, added_at)
        VALUES (?, ?, ?)
        ON CONFLICT(issue_id) DO UPDATE
        SET filepath = excluded.filepath, added_at = excluded.added_at;
        """,
        ((issue_id, filepath, now) for issue_id in issue_ids)
    )
    return


def get_awaiting_tagging(volume_id: int) -> Set[int]:
    """Get the issues of a volume that were downloaded recently and are
    waiting in the tagging folder, so don't have a file in the library yet.

    Args:
        volume_id (int): The ID of the volume.

    Returns:
        Set[int]: The IDs of the issues.
    """
    return {
        r[0] for r in get_db().execute(
            """
            SELECT a.issue_id
            FROM issues_awaiting_tagging a
            INNER JOIN issues i
            ON a.issue_id = i.id
            LEFT JOIN issues_files if
            ON i.id = if.issue_id
            WHERE i.volume_id = ?
                AND if.file_id IS NULL
                AND a.added_at >= ?;
            """,
            (volume_id, round(time()) - AWAITING_DAYS * 24 * 60 * 60)
        )
    }


def clear_awaiting_tagging(
    volume_id: int,
    issue_id: Union[int, None] = None
) -> None:
    """Stop treating issues as waiting in the tagging folder, e.g. because
    the wrong file was downloaded and deleted. Automatic downloads will look
    for them again.

    Args:
        volume_id (int): The ID of the volume.
        issue_id (Union[int, None], optional): Only clear this issue.
            Defaults to None, which clears every issue of the volume.
    """
    get_db().execute(
        """
        DELETE FROM issues_awaiting_tagging
        WHERE issue_id IN (
            SELECT id FROM issues
            WHERE volume_id = :volume_id
                AND (:issue_id IS NULL OR id = :issue_id)
        );
        """,
        {'volume_id': volume_id, 'issue_id': issue_id}
    )
    return
