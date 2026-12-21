# -*- coding: utf-8 -*-

"""
Library, volume and issue classes and Refresh & Scan
"""

from __future__ import annotations

from asyncio import run
from datetime import datetime, timedelta
from functools import lru_cache
from io import BytesIO
from os.path import dirname, exists, isdir, relpath, samefile
from re import IGNORECASE, compile
from time import time
from typing import Any, Dict, Iterable, List, Mapping, Set, Tuple, Union

from typing_extensions import assert_never

from backend.base.custom_exceptions import (InvalidKeyValue, IssueNotFound,
                                            KeyNotFound, TaskForVolumeRunning,
                                            VolumeAlreadyAdded,
                                            VolumeDownloadedFor,
                                            VolumeNotFound)
from backend.base.definitions import (BaseEnum, Constants, FileData,
                                      GeneralFileData, IssueData,
                                      LibraryFilter, LibrarySorting,
                                      AutoDownloadMode, MonitorScheme,
                                      SpecialVersion, VolumeData)
from backend.base.files import (change_basefolder, create_folder,
                                delete_empty_child_folders,
                                delete_empty_parent_folders,
                                delete_file_folder, delete_leftover_clutter,
                                folder_is_inside_folder,
                                move_folder_contents, rename_file)
from backend.base.helpers import (PortablePool, extract_year_from_date,
                                  first_of_subarrays, to_number_cv_id)
from backend.base.logging import LOGGER
from backend.implementations.comicvine import ComicVine
from backend.implementations.file_matching import scan_files
from backend.implementations.file_processing import mass_process_files
from backend.implementations.matching import match_title
from backend.implementations.root_folders import RootFolders
from backend.implementations.tagging_folder import get_awaiting_tagging
from backend.internals.db import commit, get_db
from backend.internals.db_models import FilesDB, GeneralFilesDB
from backend.internals.server import (DownloadedStatusEvent,
                                      TaskStatusEvent, WebSocket)
from backend.internals.settings import Settings

# autopep8: off
ONE_DAY = timedelta(days=1)
THIRTY_DAYS = timedelta(days=30)
split_regex = compile(r'(?<!vs)(?<!r\.i\.p)(?:(?<=[\.!\?])\s|(?<=[\.!\?]</p>)(?!$))', IGNORECASE)
remove_link_regex = compile(r'<a[^>]*>.*?</a>', IGNORECASE)
annual_regex = compile(r'\bannual\b', IGNORECASE)
omnibus_regex = compile(r'\bomnibus\b', IGNORECASE)
os_regex = compile(r'(?<!preceding\s)\bone[\- ]?shot\b(?!\scollections?)', IGNORECASE)
hc_regex = compile(r'(?<!preceding\s)\bhard[\- ]?cover\b(?!\scollections?)', IGNORECASE)
vol_regex = compile(r'^v(?:ol(?:ume)?)?\.?\s(?:\d+|(?:(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred)[-\s]{0,1})+)(?:\:\s|$)', IGNORECASE)
# autopep8: on


# region Issue
class Issue:
    def __init__(self, issue_id: int, check_existence: bool = False) -> None:
        """Create an instance.

        Args:
            issue_id (int): The ID of the issue.
            check_existence (bool, optional): Check whether the issue exists
                based on its ID.
                Defaults to False.

        Raises:
            IssueNotFound: The issue was not found. Can only be raised when
                check_existence is `True`.
        """
        self.id = issue_id

        if not check_existence:
            return

        issue_id = get_db().execute(
            "SELECT id FROM issues WHERE id = ? LIMIT 1;",
            (self.id,)
        ).fetchone()

        if issue_id is None:
            raise IssueNotFound(issue_id)
        return

    @classmethod
    @lru_cache(maxsize=3)
    def from_volume_and_calc_number(
        cls,
        volume_id: int,
        calculated_issue_number: float
    ) -> Issue:
        """Create an instance based on the volume ID and calculated issue number
        of the issue. The existance of the volume is checked.

        Args:
            volume_id (int): The ID of the volume that the issue is in.
            calculated_issue_number (float): The calculated issue number of
                the issue.

        Raises:
            IssueNotFound: No issue found with the given arguments.

        Returns:
            Issue: The instance.
        """
        issue_id: Union[int, None] = get_db().execute("""
            SELECT id
            FROM issues
            WHERE volume_id = ?
                AND calculated_issue_number = ?
            LIMIT 1;
            """,
            (volume_id, calculated_issue_number)
        ).exists()

        if not issue_id:
            raise IssueNotFound(-1)

        return cls(issue_id, check_existence=True)

    def get_data(self) -> IssueData:
        """Get data about the issue.

        Returns:
            IssueData: The data.
        """
        data = get_db().execute(
            """
            SELECT
                id, volume_id, comicvine_id,
                issue_number, calculated_issue_number,
                title, date, description,
                monitored
            FROM issues
            WHERE id = ?
            LIMIT 1;
            """,
            (self.id,)
        ).fetchonedict() or {}

        return IssueData(
            **data,
            files=self.get_files()
        )

    def get_files(self) -> List[FileData]:
        """Get all files linked to the issue.

        Returns:
            List[FileData]: List of file data.
        """
        return FilesDB.fetch(issue_id=self.id)

    def __format_value(self, key: str, value: Any, from_public: bool) -> Any:
        """Check whether the value of an attribute is allowed and convert if
        needed.

        Args:
            key (str): Key of attribute.
            value (Any): Value of attribute.
            from_public (bool): If True, only allow attributes to be changed
                that are allowed to be changed by the user.

        Raises:
            KeyNotFound: Key doesn't exist or can't be changed.
            InvalidKeyValue: Value of the key is not allowed.

        Returns:
            Any: (Converted) Attribute value.
        """
        converted_value = value

        if from_public and key not in ('monitored',):
            raise KeyNotFound(key)

        if key == 'monitored' and not isinstance(converted_value, bool):
            raise InvalidKeyValue(key, value)

        return converted_value

    def update(
        self,
        data: Mapping[str, Any],
        from_public: bool = False
    ) -> None:
        """Change attributes of the issue, in a `dict.update()` type of way.

        Args:
            data (Mapping[str, Any]): The keys and their new values.

            from_public (bool, optional): If True, only allow attributes to be
                changed that are allowed to be changed by the user.
                Defaults to False.

        Raises:
            KeyNotFound: Key doesn't exist or can't be changed.
            InvalidKeyValue: Value of the key is not allowed.
        """
        formatted_data = {}
        for key, value in data.items():
            formatted_data[key] = self.__format_value(key, value, from_public)

        cursor = get_db()
        for key, value in formatted_data.items():
            cursor.execute(
                f"UPDATE issues SET {key} = ? WHERE id = ?;",
                (value, self.id)
            )

        LOGGER.info(
            f'For issue {self.id}, changed: {formatted_data}'
        )
        return

    def delete(self) -> None:
        """Delete the issue from the database"""
        LOGGER.debug(
            "Deleting issue %d with CV ID %d",
            self.id, self.get_data().comicvine_id
        )
        FilesDB.delete_issue_linked_files(self.id)
        get_db().execute(
            "DELETE FROM issues WHERE id = ?;",
            (self.id,)
        )
        return


# region Volume
# The columns of `VolumeData`
_VOLUME_DATA_COLUMNS = """
    id, comicvine_id,
    title, alt_title,
    year, publisher, volume_number,
    description, site_url,
    monitored, monitor_new_issues,
    root_folder, folder, custom_folder,
    special_version, special_version_locked,
    last_cv_fetch
"""


class Volume:
    def __init__(self, volume_id: int, check_existence: bool = False) -> None:
        """Create an instance.

        Args:
            volume_id (int): The ID of the volume.
            check_existence (bool, optional): Check whether the volume exists
                based on its ID.
                Defaults to False.

        Raises:
            VolumeNotFound: The volume was not found. Can only be raised when
                check_existence is `True`.
        """
        self.id = volume_id

        if not check_existence:
            return

        volume_id = get_db().execute(
            "SELECT id FROM volumes WHERE id = ? LIMIT 1;",
            (self.id,)
        ).fetchone()

        if volume_id is None:
            raise VolumeNotFound(volume_id)
        return

    def get_data(self) -> VolumeData:
        """Get data about the volume.

        Returns:
            VolumeData: The data.
        """
        data = get_db().execute(
            f"""
            SELECT {_VOLUME_DATA_COLUMNS}
            FROM volumes
            WHERE id = ?
            LIMIT 1;
            """,
            (self.id,)
        ).fetchonedict() or {}

        data["special_version"] = SpecialVersion(data["special_version"])

        return VolumeData(**data)

    def get_public_data(self) -> Dict[str, Any]:
        """Get data about the volume for the public to see (the API).

        Returns:
            Dict[str, Any]: The data.
        """
        volume_info = get_db().execute("""
            SELECT
                v.id, comicvine_id,
                title, year, publisher,
                volume_number,
                special_version, special_version_locked,
                description, site_url,
                monitored, monitor_new_issues,
                v.folder, root_folder,
                last_cv_fetch,
                IFNULL(
                    (
                        SELECT changed_at
                        FROM volume_cover_sources
                        WHERE volume_id = v.id
                    ),
                    last_cv_fetch
                ) AS cover_version,
                rf.folder AS root_folder_path,
                (
                    SELECT COUNT(*)
                    FROM issues
                    WHERE volume_id = v.id
                ) AS issue_count,
                (
                    SELECT COUNT(DISTINCT issue_id)
                    FROM issues i
                    INNER JOIN issues_files if
                    ON i.id = if.issue_id
                    WHERE volume_id = v.id
                ) AS issues_downloaded,
                (
                    SELECT SUM(size) FROM (
                        SELECT DISTINCT f.id, size
                        FROM issues i
                        INNER JOIN issues_files if
                        INNER JOIN files f
                        ON i.id = if.issue_id
                            AND if.file_id = f.id
                        WHERE volume_id = v.id
                    )
                ) AS total_size
            FROM volumes v
            INNER JOIN root_folders rf
            ON v.root_folder = rf.id
            WHERE v.id = ?
            LIMIT 1;
            """,
            (self.id,)
        ).fetchonedict() or {}

        volume_info['volume_folder'] = relpath(
            volume_info['folder'],
            volume_info['root_folder_path']
        )
        del volume_info['root_folder_path']

        volume_info['issues'] = [i.todict() for i in self.get_issues()]
        volume_info['general_files'] = self.get_general_files()
        volume_info['awaiting_tagging'] = sorted(
            get_awaiting_tagging(self.id)
        )
        volume_info['auto_download'] = self.get_auto_download().value
        volume_info['wanted_issues'] = (
            [i for i, _ in self.get_open_issues()]
            if volume_info['monitored'] else
            []
        )

        return volume_info

    # Alias, better in one-liners
    # vd = Volume Data
    @property
    def vd(self) -> VolumeData:
        return self.get_data()

    def get_cover(self) -> BytesIO:
        """Get the cover of the volume.

        Returns:
            BytesIO: The cover.
        """
        cover = get_db().execute(
            "SELECT cover FROM volumes_covers WHERE volume_id = ? LIMIT 1",
            (self.id,)
        ).fetchone()[0]
        return BytesIO(cover)

    def get_ending_year(self) -> Union[int, None]:
        """Get the year of the last issue that has a release date.

        Returns:
            Union[int, None]: The release year of the last issue with a release
                date set. `None` if there is no issue or no issue with a release
                date.
        """
        last_issue_date = get_db().execute("""
            SELECT MAX(date) AS last_issue_date
            FROM issues
            WHERE volume_id = ?;
            """,
            (self.id,)
        ).exists()

        return extract_year_from_date(last_issue_date)

    def get_issue(self, issue_id: int) -> Issue:
        """Get an issue from the volume based on its issue ID. It's checked that
        the issue exists and is part of the volume.

        Args:
            issue_id (int): The ID of the issue.

        Raises:
            IssueNotFound: Issue doesn't exist or isn't part of this volume.

        Returns:
            Issue: The issue instance.
        """
        issue = Issue(issue_id, check_existence=True)
        if issue.get_data().volume_id != self.id:
            raise IssueNotFound(issue_id)
        return issue

    def get_issue_from_number(self, calculated_issue_number: float) -> Issue:
        """Get an issue from the volume based on its calculated issue number.
        It's checked that the issue exists and is part of the volume.

        Args:
            calculated_issue_number (float): The calculated issue number of the
                issue.

        Raises:
            IssueNotFound: Issue doesn't exist or isn't part of this volume.

        Returns:
            Issue: The issue instance.
        """
        return Issue.from_volume_and_calc_number(
            self.id,
            calculated_issue_number
        )

    def get_issues(self, _skip_files: bool = False) -> List[IssueData]:
        """Get a list of the issues that are in the volume.

        Args:
            _skip_files (bool, optional): Don't fetch the files matched to
                each issue. Saves quite a bit of time.
                Defaults to False.

        Returns:
            List[IssueData]: The list of issues.
        """
        cursor = get_db()
        issues = cursor.execute("""
            SELECT
                id, volume_id, comicvine_id,
                issue_number, calculated_issue_number,
                title, date, description,
                monitored
            FROM issues
            WHERE volume_id = ?
            ORDER BY date, calculated_issue_number
            """,
            (self.id,)
        ).fetchalldict()

        file_mapping: Dict[int, List[FileData]] = {}
        if not _skip_files:
            cursor.execute("""
                SELECT i.id AS issue_id, f.id AS file_id, filepath, size
                FROM files f
                INNER JOIN issues_files if
                    ON f.id = if.file_id
                INNER JOIN issues i
                    ON if.issue_id = i.id
                WHERE i.volume_id = ?
                ORDER BY filepath;
                """,
                (self.id,)
            )
            for file in cursor:
                file_mapping.setdefault(file[0], []).append({
                    "id": file["file_id"],
                    "filepath": file["filepath"],
                    "size": file["size"]
                })

        result = [
            IssueData(
                **i,
                files=file_mapping.get(i["id"], [])
            )
            for i in issues
        ]
        return result

    def get_open_issues(
        self,
        monitored_only: bool = True
    ) -> List[Tuple[int, float]]:
        """Get the issues that are not matched to a file.

        Args:
            monitored_only (bool, optional): Only return the issues that
                Kapowarr should download on its own: the monitored ones, or
                all of them if the series is set to download every missing
                issue. Turn off for searches the user started by hand, which
                should look for every missing issue.
                Defaults to True.

        Returns:
            List[Tuple[int, float]]: The ID and calculated issue number of
                the open issues.
        """
        awaiting: Set[int] = set()
        if monitored_only:
            # Don't download again what's waiting in the tagging folder
            awaiting = get_awaiting_tagging(self.id)

            if self.get_auto_download() == AutoDownloadMode.MISSING:
                monitored_only = False

        open_issues = get_db().execute(
            f"""
            SELECT i.id, i.calculated_issue_number
            FROM issues i
            LEFT JOIN issues_files if
            ON i.id = if.issue_id
            WHERE
                file_id IS NULL
                AND volume_id = ?
                {'AND monitored = 1' if monitored_only else ''}
            ORDER BY i.calculated_issue_number;
            """,
            (self.id,)
        ).fetchall()
        return [i for i in open_issues if i[0] not in awaiting]

    def get_all_files(self) -> List[FileData]:
        """Get the files and general files matched to the volume.

        Returns:
            List[FileData]: List of files.
        """
        result = FilesDB.fetch(volume_id=self.id)
        result.extend(GeneralFilesDB.fetch(self.id))
        return result

    def get_general_files(self) -> List[GeneralFileData]:
        """Get the general files linked to the volume.

        Returns:
            List[GeneralFileData]: The general files.
        """
        return GeneralFilesDB.fetch(self.id)

    def __format_value(self, key: str, value: Any, from_public: bool) -> Any:
        """Check whether the value of an attribute is allowed and convert if
        needed.

        Args:
            key (str): Key of attribute.
            value (Any): Value of attribute.
            from_public (bool): If True, only allow attributes to be changed
                that are allowed to be changed by the user.

        Raises:
            KeyNotFound: Key doesn't exist or can't be changed.
            InvalidKeyValue: Value of the key is not allowed.

        Returns:
            Any: (Converted) Attribute value.
        """
        if from_public:
            key_collection = (
                'monitored',
                'monitor_new_issues',
                'special_version',
                'special_version_locked'
            )

        else:
            key_collection = VolumeData.__annotations__.keys()

        # Confirm that key exists
        if key not in key_collection:
            raise KeyNotFound(key)

        key_data = VolumeData.__dataclass_fields__[key]

        if issubclass(key_data.type, BaseEnum):
            # Convert string to Enum value
            try:
                value = key_data.type(value)
            except ValueError:
                raise InvalidKeyValue(key, value)

        # Confirm data type of submitted value
        if not isinstance(value, key_data.type):
            raise InvalidKeyValue(key, value)

        return value

    def update(
        self,
        data: Mapping[str, Any],
        from_public: bool = False
    ) -> None:
        """Change attributes of the volume, in a `dict.update()` type of way.

        Args:
            data (Mapping[str, Any]): The keys and their new values.

            from_public (bool, optional): If True, only allow attributes to be
                changed that are allowed to be changed by the user.
                Defaults to False.

        Raises:
            KeyNotFound: Key doesn't exist or can't be changed.
            InvalidKeyValue: Value of the key is not allowed.
        """
        formatted_data = {
            key: self.__format_value(key, value, from_public)
            for key, value in data.items()
        }

        cursor = get_db()
        for key, value in formatted_data.items():
            cursor.execute(
                f"UPDATE volumes SET {key} = ? WHERE id = ?;",
                (value, self.id)
            )

        LOGGER.info(
            f'For volume {self.id}, changed: {formatted_data}'
        )

        return

    def get_auto_download(self) -> AutoDownloadMode:
        """Get what Kapowarr downloads for this volume on its own.

        Returns:
            AutoDownloadMode: The mode. For volumes that were set up with the
                separate monitoring flags, it's worked out from those.
        """
        cursor = get_db()
        monitored, monitor_new_issues = cursor.execute(
            "SELECT monitored, monitor_new_issues FROM volumes WHERE id = ?;",
            (self.id,)
        ).fetchone()
        if not monitored:
            return AutoDownloadMode.OFF

        stored = cursor.execute(
            "SELECT mode FROM volume_auto_download WHERE volume_id = ?;",
            (self.id,)
        ).fetchone()
        if stored and stored[0] != AutoDownloadMode.OFF.value:
            return AutoDownloadMode(stored[0])

        # Monitored using the separate flags (e.g. by upstream's UI, the mass
        # editor or the API). Every missing issue monitored, and new issues
        # too, is the same as MISSING. Anything else is a custom pick.
        unwanted_missing = cursor.execute("""
            SELECT COUNT(*)
            FROM issues i
            LEFT JOIN issues_files if
            ON i.id = if.issue_id
            WHERE
                file_id IS NULL
                AND volume_id = ?
                AND monitored = 0;
            """,
            (self.id,)
        ).fetchone()[0]
        if monitor_new_issues and not unwanted_missing:
            return AutoDownloadMode.MISSING
        return AutoDownloadMode.CUSTOM

    def set_auto_download(self, mode: AutoDownloadMode) -> None:
        """Set what Kapowarr downloads for this volume on its own, and update
        the monitoring flags of the volume and its issues to match.

        Args:
            mode (AutoDownloadMode): The new mode.
        """
        cursor = get_db()
        if mode == AutoDownloadMode.OFF:
            # Leave the issue flags alone, so switching back to a custom
            # pick keeps the picked issues.
            self.update({'monitored': False, 'monitor_new_issues': False})

        elif mode == AutoDownloadMode.NEW:
            self.update({'monitored': True, 'monitor_new_issues': True})
            self.apply_monitor_scheme(MonitorScheme.NONE)

        elif mode == AutoDownloadMode.MISSING:
            self.update({'monitored': True, 'monitor_new_issues': True})
            cursor.execute("""
                UPDATE issues
                SET monitored = (
                    SELECT COUNT(*) = 0
                    FROM issues_files if
                    WHERE if.issue_id = issues.id
                )
                WHERE volume_id = ?;
                """,
                (self.id,)
            )

        elif mode == AutoDownloadMode.CUSTOM:
            self.update({'monitored': True})

        else:
            assert_never(mode)

        cursor.execute("""
            INSERT INTO volume_auto_download(volume_id, mode)
            VALUES (?, ?)
            ON CONFLICT(volume_id) DO UPDATE SET mode = excluded.mode;
            """,
            (self.id, mode.value)
        )
        LOGGER.info(
            'For volume %d, set automatic downloads to %s',
            self.id, mode.value
        )
        return

    def apply_monitor_scheme(self, monitoring_scheme: MonitorScheme) -> None:
        """Apply a monitoring scheme to the issues of the volume.

        Args:
            monitoring_scheme (MonitorScheme): The monitoring scheme to apply.
        """
        cursor = get_db()

        if monitoring_scheme == MonitorScheme.NONE:
            cursor.execute("""
                UPDATE issues
                SET monitored = 0
                WHERE volume_id = ?;
                """,
                (self.id,)
            )

        elif monitoring_scheme == MonitorScheme.MISSING:
            cursor.execute("""
                WITH missing_issues AS (
                    SELECT id
                    FROM issues i
                    LEFT JOIN issues_files if
                    ON i.id = if.issue_id
                    WHERE volume_id = ?
                        AND if.issue_id IS NULL
                )
                UPDATE issues
                SET monitored = 0
                WHERE
                    volume_id = ?
                    AND id NOT IN missing_issues;
                """,
                (self.id, self.id)
            )

        elif monitoring_scheme == MonitorScheme.ALL:
            cursor.execute("""
                UPDATE issues
                SET monitored = 1
                WHERE volume_id = ?;
                """,
                (self.id,)
            )

        else:
            assert_never(monitoring_scheme)

        return

    def __volume_folder_used_by_other_volume(
        self,
        volume_folder: str
    ) -> bool:
        """Check whether the given volume folder is used by another volume. I.e.
        whether two volumes use the same volume folder.

        Args:
            volume_folder (str): The volume folder to check for.

        Returns:
            bool: Whether it's also used by another volume.
        """
        return get_db().execute(
            "SELECT 1 FROM volumes WHERE folder = ? AND id != ? LIMIT 1;",
            (volume_folder, self.id)
        ).exists() is not None

    def change_root_folder(self, new_root_folder_id: int) -> None:
        """Change the root folder of the volume. Updates the path in the
        database, creates the new folder (if needed) and moves the files (if any).

        Args:
            new_root_folder_id (int): The root folder ID of the new root folder.
        """
        volume_data = self.get_data()
        if volume_data.root_folder == new_root_folder_id:
            return

        root_folders = RootFolders()
        current_root_folder = root_folders[volume_data.root_folder]
        new_root_folder = root_folders[new_root_folder_id]

        LOGGER.info(
            "Changing root folder of volume %d from %s to %s",
            self.id, current_root_folder, new_root_folder
        )

        # Move files
        file_changes = change_basefolder(
            (f["filepath"] for f in self.get_all_files()),
            current_root_folder,
            new_root_folder
        )
        for old_name, new_name in file_changes.items():
            rename_file(
                old_name,
                new_name
            )
        if isdir(volume_data.folder):
            delete_empty_child_folders(volume_data.folder)

        # Update filepaths in database
        FilesDB.update_filepaths(file_changes)

        # Update volume data in database
        new_folder = change_basefolder(
            (volume_data.folder,),
            current_root_folder,
            new_root_folder
        )[volume_data.folder]
        self.update({
            'root_folder': new_root_folder_id,
            'folder': new_folder
        })

        if not self.__volume_folder_used_by_other_volume(volume_data.folder):
            # Current volume folder is not also used by another volume,
            # so carry unregistered sidecars along and delete it if empty.
            move_folder_contents(volume_data.folder, new_folder)
            delete_empty_parent_folders(
                volume_data.folder,
                current_root_folder
            )

        if Settings().sv.create_empty_volume_folders:
            create_folder(new_folder)

        mass_process_files(self.id)

        return

    def change_volume_folder(
        self,
        new_volume_folder: Union[str, None]
    ) -> None:
        """Change the volume folder of the volume. Updates the path in the
        database, creates the new folder (if needed) and moves the files (if any).

        Args:
            new_volume_folder (Union[str, None]): The new folder, or `None` if
                the default folder should be generated and used.
        """
        from backend.implementations.naming import generate_volume_folder_path

        volume_data = self.get_data()
        root_folder = RootFolders()[volume_data.root_folder]
        current_volume_folder = volume_data.folder
        new_volume_folder = generate_volume_folder_path(
            root_folder, volume_data, new_volume_folder
        )

        if current_volume_folder == new_volume_folder:
            return

        LOGGER.info(
            "Changing volume folder of volume %d from %s to %s",
            self.id, current_volume_folder, new_volume_folder
        )

        # Move files
        file_changes = change_basefolder(
            (f["filepath"] for f in self.get_all_files()),
            current_volume_folder,
            new_volume_folder
        )
        for old_name, new_name in file_changes.items():
            rename_file(
                old_name,
                new_name
            )
        if isdir(current_volume_folder):
            delete_empty_child_folders(current_volume_folder)

        # Update filepaths in database
        FilesDB.update_filepaths(file_changes)

        # Update volume data in database
        self.update({
            'custom_folder': new_volume_folder is not None,
            'folder': new_volume_folder
        })

        if Settings().sv.create_empty_volume_folders:
            create_folder(new_volume_folder)

        folder_is_shared = self.__volume_folder_used_by_other_volume(
            current_volume_folder
        )
        if not folder_is_shared:
            move_folder_contents(current_volume_folder, new_volume_folder)

        # Delete old folder if possible
        if isdir(new_volume_folder) and folder_is_inside_folder(
            new_volume_folder, current_volume_folder
        ):
            # New folder is parent of current folder,
            # so delete up to new folder.
            delete_empty_parent_folders(
                current_volume_folder,
                new_volume_folder
            )

        elif not folder_is_shared:
            # Current volume folder is not also used by another volume,
            # so we can delete it if empty.
            delete_empty_parent_folders(
                current_volume_folder,
                root_folder
            )

        mass_process_files(self.id)

        return

    def delete(self, delete_folder: bool = False) -> None:
        """Delete the volume from the library.

        Args:
            delete_folder (bool, optional): Also delete the volume folder and
                its contents.
                Defaults to False.

        Raises:
            TaskForVolumeRunning: There is a task queued for the volume.
            VolumeDownloadedFor: There is a download queued for the volume.
        """
        from backend.features.download_queue import DownloadHandler
        from backend.features.tasks import TaskHandler

        LOGGER.info(
            "Deleting volume %d with delete_folder=%s",
            self.id, delete_folder
        )

        # Check if there is no task running for the volume
        if TaskHandler.task_for_volume_running(self.id):
            raise TaskForVolumeRunning(self.id)

        # Check if nothing is downloading for the volume
        if DownloadHandler().download_for_volume_queued(self.id):
            raise VolumeDownloadedFor(self.id)

        volume_data = self.get_data()
        if delete_folder and exists(volume_data.folder):
            root_folder = RootFolders()[volume_data.root_folder]
            for f in self.get_all_files():
                delete_file_folder(f["filepath"])

            # Apps like Panels leave a hidden .Panels folder (and the OS
            # leaves files like .DS_Store) behind, which would otherwise
            # keep the volume folder from being removed.
            if not samefile(volume_data.folder, root_folder):
                delete_leftover_clutter(volume_data.folder)
            delete_empty_child_folders(volume_data.folder)
            delete_empty_parent_folders(
                volume_data.folder,
                root_folder,
                ignore_clutter=True
            )

        # Delete file entries
        # ON DELETE CASCADE will take care of issues_files
        FilesDB.delete_linked_files(self.id)

        # Delete metadata entries
        # ON DELETE CASCADE will take care of issues
        get_db().execute("DELETE FROM volumes WHERE id = ?", (self.id,))

        return

    def __repr__(self) -> str:
        return f'<{self.__class__.__name__}; ID {self.id}>'


# region Library
class Library:
    @classmethod
    def get_public_volumes(
        cls,
        sort: LibrarySorting = LibrarySorting.TITLE,
        filter: Union[LibraryFilter, int, None] = None,
        *,
        include_description: bool = True,
        _volume_ids: Union[List[int], None] = None
    ) -> List[Dict[str, Any]]:
        """Get all the volumes in the library.

        Args:
            sort (LibrarySorting, optional): How to sort the list.
                Defaults to LibrarySorting.TITLE.

            filter (Union[LibraryFilter, None], optional): Apply a filter to
                the list if not `None`.
                Defaults to None.

            include_description (bool, optional): Include the description of
                each volume. The library page doesn't show them, and they make
                up most of the response.
                Defaults to True.

            _volume_ids (Union[List[int], None], optional): Restrict aggregation
                to these IDs after title matching. None includes all volumes.

        Returns:
            List[Dict[str, Any]]: The list of volumes in the library.
        """
        if isinstance(filter, LibraryFilter):
            sql_filter = filter.value
        elif isinstance(filter, int):
            sql_filter = ''
            _volume_ids = [
                i for i in first_of_subarrays(get_db().execute(
                    "SELECT id FROM volumes WHERE comicvine_id = ?;",
                    (filter,)
                ))
                if _volume_ids is None or i in _volume_ids
            ]
        else:
            sql_filter = ''

        # Counting only the volumes asked for keeps searches fast in a big
        # library, instead of counting every volume and then filtering.
        issue_scope = joined_scope = ''
        if _volume_ids is not None:
            if not _volume_ids:
                return []
            # IDs originate from SQLite; literals avoid its bound-variable limit.
            id_list = ",".join(str(int(i)) for i in _volume_ids)
            id_filter = f"id IN ({id_list})"
            sql_filter += (" AND " if sql_filter else "WHERE ") + id_filter
            issue_scope = f"WHERE volume_id IN ({id_list})"
            joined_scope = f"WHERE i.volume_id IN ({id_list})"

        # Every count is computed once for all volumes with GROUP BY, instead of
        # with correlated subqueries that run again for each volume.
        volumes = get_db().execute(f"""
            WITH
                issue_counts AS (
                    SELECT
                        volume_id,
                        COUNT(id) AS issue_count,
                        COUNT(CASE WHEN monitored = 1 THEN 1 END)
                            AS issue_count_monitored,
                        MAX(date) AS last_issue_date
                    FROM issues
                    {issue_scope}
                    GROUP BY volume_id
                ),
                downloaded_counts AS (
                    SELECT
                        i.volume_id,
                        COUNT(DISTINCT if.issue_id) AS issues_downloaded,
                        COUNT(DISTINCT CASE WHEN i.monitored = 1
                            THEN if.issue_id END)
                            AS issues_downloaded_monitored
                    FROM issues_files if
                    INNER JOIN issues i
                    ON i.id = if.issue_id
                    {joined_scope}
                    GROUP BY i.volume_id
                ),
                file_sizes AS (
                    SELECT volume_id, SUM(size) AS total_size
                    FROM (
                        SELECT DISTINCT i.volume_id, f.id, f.size
                        FROM issues_files if
                        INNER JOIN issues i
                        ON i.id = if.issue_id
                        INNER JOIN files f
                        ON f.id = if.file_id
                        {joined_scope}
                    )
                    GROUP BY volume_id
                )
            SELECT
                id, comicvine_id,
                title, year, publisher,
                volume_number, {'description,' if include_description else ''}
                monitored, monitor_new_issues,
                folder, last_cv_fetch, cover_version,
                issue_count, issue_count_monitored,
                issues_downloaded, issues_downloaded_monitored,
                total_size
            FROM (
                SELECT
                    v.id, v.comicvine_id,
                    v.title, v.year, v.publisher,
                    v.volume_number, {'v.description,' if include_description else ''}
                    v.monitored, v.monitor_new_issues,
                    v.folder, v.last_cv_fetch,
                    IFNULL(cs.changed_at, v.last_cv_fetch) AS cover_version,
                    IFNULL(ic.issue_count, 0) AS issue_count,
                    IFNULL(ic.issue_count_monitored, 0)
                        AS issue_count_monitored,
                    IFNULL(dc.issues_downloaded, 0) AS issues_downloaded,
                    IFNULL(dc.issues_downloaded_monitored, 0)
                        AS issues_downloaded_monitored,
                    fs.total_size,
                    ic.last_issue_date
                FROM volumes v
                LEFT JOIN issue_counts ic
                ON ic.volume_id = v.id
                LEFT JOIN downloaded_counts dc
                ON dc.volume_id = v.id
                LEFT JOIN file_sizes fs
                ON fs.volume_id = v.id
                LEFT JOIN volume_cover_sources cs
                ON cs.volume_id = v.id
            )
            {sql_filter}
            ORDER BY {sort.value};
            """
        ).fetchalldict()

        return volumes

    @classmethod
    def search(
        cls,
        query: str,
        sort: LibrarySorting = LibrarySorting.TITLE,
        filter: Union[LibraryFilter, None] = None,
        *,
        include_description: bool = True
    ) -> List[Dict[str, Any]]:
        """Search in the library with a query.

        Args:
            query (str): The query to search with.

            sort (LibrarySorting, optional): How to sort the list.
                Defaults to LibrarySorting.TITLE.

            filter (Union[LibraryFilters, None], optional): Apply a filter to
                the list if not `None`.
                Defaults to None.

            include_description (bool, optional): Include the description of
                each volume.
                Defaults to True.

        Returns:
            List[Dict[str, Any]]: The resulting list of matching volumes
                in the library.
        """
        if query.startswith(('4050-', 'cv:')):
            try:
                cv_id = to_number_cv_id((query,))[0]
                volumes = cls.get_public_volumes(
                    sort, cv_id, include_description=include_description
                )

            except ValueError:
                volumes = []

        else:
            matching_ids = [
                volume_id
                for volume_id, title in get_db().execute("SELECT id, title FROM volumes;")
                if match_title(title, query, allow_contains=True)
            ]
            volumes = cls.get_public_volumes(
                sort, filter,
                include_description=include_description,
                _volume_ids=matching_ids
            )

        return volumes

    @classmethod
    def get_stats(cls) -> Dict[str, int]:
        """Get library statistics.

        Returns:
            Dict[str, int]: The statistics.
        """
        result = get_db().execute("""
            WITH v AS (
                SELECT COUNT(*) AS volumes,
                    SUM(monitored) AS monitored
                FROM volumes
            )
            SELECT
                v.volumes,
                v.monitored,
                v.volumes - v.monitored AS unmonitored,
                (SELECT COUNT(*) FROM issues) AS issues,
                (SELECT COUNT(DISTINCT issue_id) FROM issues_files) AS downloaded_issues,
                (SELECT COUNT(*) FROM files) AS files,
                (SELECT IFNULL(SUM(size), 0) FROM files) AS total_file_size
            FROM v;
        """).fetchonedict() or {}
        return result

    @classmethod
    def get_volumes(cls) -> List[int]:
        """Get a list of the IDs of all the volumes.

        Returns:
            List[int]: The list of IDs.
        """
        return first_of_subarrays(get_db().execute(
            "SELECT id FROM volumes;"
        ))

    @classmethod
    def get_all_volume_data(cls) -> Dict[int, VolumeData]:
        """Get the data of every volume in the library, in one query.

        Returns:
            Dict[int, VolumeData]: The volume ID mapped to its data.
        """
        result: Dict[int, VolumeData] = {}
        for data in get_db().execute(
            f"SELECT {_VOLUME_DATA_COLUMNS} FROM volumes;"
        ).fetchalldict():
            data["special_version"] = SpecialVersion(data["special_version"])
            result[data["id"]] = VolumeData(**data)
        return result

    @classmethod
    def get_volume(cls, volume_id: int) -> Volume:
        """Get a volume from the library.

        Args:
            volume_id (int): The ID of the volume.

        Raises:
            VolumeNotFound: The ID doesn't map to any volume in the library.

        Returns:
            Volume: The volume.
        """
        return Volume(volume_id, check_existence=True)

    @classmethod
    def get_issue(cls, issue_id: int) -> Issue:
        """Get an issue from the library.

        Args:
            issue_id (int): The ID of the issue.

        Raises:
            IssueNotFound: The ID doesn't map to any issue in the library.

        Returns:
            Issue: The issue.
        """
        return Issue(issue_id, check_existence=True)

    @classmethod
    def _cv_to_id(cls, comicvine_id: int) -> Union[int, None]:
        """Find the volume ID based on the CV ID.

        Args:
            comicvine_id (int): The CV ID of the volume to check for.

        Returns:
            bool: The volume ID with the given CV ID, or `None` if not found.
        """
        return get_db().execute(
            "SELECT id FROM volumes WHERE comicvine_id = ? LIMIT 1;",
            (comicvine_id,)
        ).exists()

    @classmethod
    def add(
        cls,
        comicvine_id: int,
        root_folder_id: int,
        monitored: bool = False,
        monitor_scheme: MonitorScheme = MonitorScheme.NONE,
        monitor_new_issues: bool = False,
        volume_folder: Union[str, None] = None,
        special_version: Union[SpecialVersion, None] = None,
        auto_search: bool = False
    ) -> int:
        """Add a volume to the library.

        Args:
            comicvine_id (int): The CV ID of the volume.

            root_folder_id (int): The ID of the rootfolder in which
                the volume folder will be.

            monitored (bool): Whether the volume should be monitored.

            monitor_scheme (MonitorScheme, optional): Which issues to monitor.
                Defaults to `MonitorScheme.ALL`.

            monitor_new_issues (bool, optional): Whether to monitor new issues.
                Defaults to True.

            volume_folder (Union[str, None], optional): Custom volume folder.
                Defaults to None.

            special_version (Union[SpecialVersion, None], optional): Give `None`
                to let Kapowarr determine the special version ('auto').
                Otherwise, give a `SpecialVersion` to override and lock the
                special version state.

                Defaults to None.

            auto_search (bool, optional): Start an auto search for the volume
                after adding it.
                Defaults to False.

        Raises:
            RootFolderNotFound: The root folder with the given ID was not found.
            VolumeAlreadyAdded: The volume already exists in the library.
            InvalidKeyValue: The API key of the metadata source is invalid.
            VolumeNotMatched: The ID doesn't map to any volume.
            MetadataSourceRateLimitReached: The metadata source rate limit is
                reached.

        Returns:
            int: The ID of the new volume.
        """
        from backend.implementations.naming import generate_volume_folder_path

        LOGGER.info(
            'Adding a volume to the library: '
            'CV ID %d, RF ID %d, M %s, MS %s, MNI %s, VF %s, SV %s',
            comicvine_id,
            root_folder_id,
            monitored,
            monitor_scheme.value,
            monitor_new_issues,
            volume_folder,
            special_version
        )

        potential_volume_id = cls._cv_to_id(comicvine_id)
        if potential_volume_id:
            raise VolumeAlreadyAdded(comicvine_id, potential_volume_id)

        # Raises RootFolderNotFound when ID is invalid
        root_folder = RootFolders().get_one(root_folder_id)

        vd = run(ComicVine().fetch_volume(comicvine_id))

        cursor = get_db()
        with cursor:
            volume_id = cursor.execute(
                """
                INSERT INTO volumes(
                    comicvine_id,
                    title,
                    alt_title,
                    year,
                    publisher,
                    volume_number,
                    description,
                    site_url,
                    monitored,
                    monitor_new_issues,
                    root_folder,
                    custom_folder,
                    last_cv_fetch,
                    special_version,
                    special_version_locked
                ) VALUES (
                    :comicvine_id, :title, :alt_title,
                    :year, :publisher, :volume_number, :description,
                    :site_url, :monitored, :monitor_new_issues,
                    :root_folder, :custom_folder,
                    :last_cv_fetch, :special_version, :special_version_locked
                );
                """,
                {
                    "comicvine_id": vd["comicvine_id"],
                    "title": vd["title"],
                    "alt_title": (vd["aliases"] or [None])[0],
                    "year": vd["year"],
                    "publisher": vd["publisher"],
                    "volume_number": vd["volume_number"],
                    "description": vd["description"],
                    "site_url": vd["site_url"],
                    "monitored": monitored,
                    "monitor_new_issues": monitor_new_issues,
                    "root_folder": root_folder.id,
                    "custom_folder": volume_folder is not None,
                    "last_cv_fetch": round(time()),
                    "special_version": None,
                    "special_version_locked": special_version is not None
                }
            ).lastrowid

            cursor.execute(
                """
                INSERT INTO volumes_covers(volume_id, cover)
                VALUES (:volume_id, :cover);
                """,
                {
                    "volume_id": volume_id,
                    "cover": vd["cover"]
                }
            )
            if vd["cover"]:
                _record_cover_sources(
                    cursor, ((volume_id, vd["cover_link"]),)
                )

            cursor.executemany("""
                INSERT INTO issues(
                    volume_id,
                    comicvine_id,
                    issue_number,
                    calculated_issue_number,
                    title,
                    date,
                    description,
                    monitored
                ) VALUES (
                    :volume_id, :comicvine_id,
                    :issue_number, :calculated_issue_number,
                    :title, :date, :description,
                    :monitored
                );
                """,
                (
                    {
                        "volume_id": volume_id,
                        "comicvine_id": i["comicvine_id"],
                        "issue_number": i["issue_number"],
                        "calculated_issue_number": i["calculated_issue_number"],
                        "title": i["title"],
                        "date": i["date"],
                        "description": i["description"],
                        "monitored": True
                    }
                    for i in vd["issues"] or []
                )
            )

            volume = Volume(volume_id)

            if special_version is None:
                special_version = determine_special_version(volume.id)
            volume.update({'special_version': special_version})

            folder = generate_volume_folder_path(
                root_folder.folder,
                volume.get_data(),
                volume_folder
            )
            volume.update({'folder': folder})

            if Settings().sv.create_empty_volume_folders:
                create_folder(folder)
                scan_files(volume_id)

            volume.apply_monitor_scheme(monitor_scheme)

            mass_process_files(volume_id)

        if auto_search and Settings().sv.downloads_enabled:
            from backend.features.tasks import AutoSearchVolume, TaskHandler

            # Volume is accessed from different thread so changes must be saved,
            # but that's already done by the completion of the transaction above
            task = AutoSearchVolume(volume_id)
            TaskHandler().add(task)

        LOGGER.info(
            f'Added volume with CV ID {comicvine_id} and ID {volume_id}'
        )
        return volume_id


# region Refresh & Scan
def determine_special_version(volume_id: int) -> SpecialVersion:
    """Determine what Special Version a volume is, if any.

    Args:
        volume_id (int): The ID of the volume to determine for.

    Returns:
        SpecialVersion: The result.
    """
    volume = Volume(volume_id)
    volume_data = volume.get_data()
    issues = volume.get_issues()
    one_issue = len(issues) == 1

    if issues and all(
        vol_regex.search(i.title or '')
        for i in issues
    ):
        return SpecialVersion.VOLUME_AS_ISSUE

    if one_issue:
        if omnibus_regex.search(volume_data.title):
            return SpecialVersion.OMNIBUS

        if os_regex.search(volume_data.title):
            return SpecialVersion.ONE_SHOT

        if hc_regex.search(volume_data.title):
            return SpecialVersion.HARD_COVER

        issue_title = (issues[0].title or '').lower().replace(' ', '')

        if issue_title == 'omnibus':
            return SpecialVersion.OMNIBUS

        if issue_title in ('hc', 'hard-cover', 'hardcover'):
            return SpecialVersion.HARD_COVER

        if issue_title in ('os', 'one-shot', 'oneshot'):
            return SpecialVersion.ONE_SHOT

    if 'annual' in volume_data.title.lower():
        # Volume is annual
        return SpecialVersion.NORMAL

    if volume_data.description:
        # Look for Special Version in first sentence of description. Only first
        # sentence as to avoid false hits, like referring to another volume that
        # is a Special Version in the description (e.g. "Included in the TPB")
        first_sentence = split_regex.split(volume_data.description)[0]
        first_sentence = remove_link_regex.sub('', first_sentence)

        if one_issue and omnibus_regex.search(first_sentence):
            return SpecialVersion.OMNIBUS

        if one_issue and os_regex.search(first_sentence):
            return SpecialVersion.ONE_SHOT

        if one_issue and hc_regex.search(first_sentence):
            return SpecialVersion.HARD_COVER

        if annual_regex.search(first_sentence):
            return SpecialVersion.NORMAL

    if one_issue and issues[0].date:
        thirty_plus_days_ago = (
            datetime.now() - datetime.strptime(issues[0].date, "%Y-%m-%d")
            > THIRTY_DAYS
        )

        # The volume only has one issue. If the issue was released in the last
        # month, then we'll assume it's just a new volume that has only released
        # one issue up to this point. If the issue was released more than a
        # month ago, then we'll assume it's a TPB.
        if thirty_plus_days_ago:
            return SpecialVersion.TPB

    return SpecialVersion.NORMAL


def _record_cover_sources(
    cursor: Any,
    covers: Iterable[Tuple[int, str]]
) -> None:
    """Note where the stored covers came from and when they changed. The link
    lets a refresh skip covers that didn't change, and the time is the version
    of the cover that pages use so that browsers can keep it.

    Args:
        cursor (Any): The database cursor.
        covers (Iterable[Tuple[int, str]]): The volume IDs with the link of
            the cover that was just stored for them.
    """
    cursor.executemany("""
        INSERT INTO volume_cover_sources(volume_id, cover_link, changed_at)
        VALUES (?, ?, ?)
        ON CONFLICT(volume_id) DO UPDATE SET
            cover_link = excluded.cover_link,
            changed_at = excluded.changed_at;
        """,
        ((volume_id, link, round(time())) for volume_id, link in covers)
    )
    return


def refresh_and_scan(
    volume_id: Union[int, None] = None,
    update_websocket: bool = False,
    allow_skipping: bool = True
) -> None:
    """Refresh and scan one or more volumes, which means to pull metadata from
    the online database and to scan for files.

    Args:
        volume_id (Union[int, None], optional): The ID of the volume if it is
            desired to only refresh and scan one. If left to `None`, all volumes
            are refreshed and scanned.
            Defaults to None.

        update_websocket (bool, optional): Send task progress updates over
            the websocket.
            Defaults to False.

        allow_skipping (bool, optional): Skip refreshing the metadata of
            volumes that have been updated in the last 24 hours or that have
            the same amount of issues as what the metadata source reports.
            Files are always scanned for every volume asked for, also when
            fetching the metadata fails.
            Defaults to True.

    Raises:
        InvalidKeyValue: The API key of the metadata source is invalid.
    """
    try:
        _refresh_metadata(volume_id, allow_skipping)
    finally:
        # Always scan, even when Comic Vine couldn't be reached or nothing
        # needed new metadata, so the database keeps matching what is on disk.
        _scan_volume_files(volume_id, update_websocket)

    return


def _refresh_metadata(
    volume_id: Union[int, None],
    allow_skipping: bool
) -> None:
    """Pull metadata from Comic Vine for one volume, or for all volumes that
    are due for it. See `refresh_and_scan()`."""
    current_time = datetime.now()
    one_day_ago = current_time - ONE_DAY
    thirty_days_ago = current_time - THIRTY_DAYS

    cursor = get_db()
    if volume_id:
        cursor.execute("""
            SELECT comicvine_id, id, last_cv_fetch
            FROM volumes
            WHERE id = ?
            LIMIT 1;
            """,
            (volume_id,)
        )

    else:
        cursor.execute("""
            SELECT comicvine_id, id, last_cv_fetch
            FROM volumes
            WHERE last_cv_fetch <= ?
            ORDER BY last_cv_fetch ASC;
            """,
            (
                one_day_ago.timestamp()
                if allow_skipping else
                current_time.timestamp(),
            )
        )

    cv_to_id_fetch: Dict[int, Tuple[int, int]] = {
        e["comicvine_id"]: (e["id"], e["last_cv_fetch"])
        for e in cursor
    }
    if not cv_to_id_fetch:
        return

    # Update volumes
    # Covers whose link hasn't changed aren't downloaded and stored again.
    # The daily refresh would otherwise fetch every cover in the library.
    known_cover_links: Dict[int, str] = dict(cursor.execute("""
        SELECT v.comicvine_id, cs.cover_link
        FROM volume_cover_sources cs
        INNER JOIN volumes v
        ON v.id = cs.volume_id;
    """).fetchall())

    cv = ComicVine()
    volume_datas = filtered_volume_datas = run(
        cv.fetch_volumes(tuple(cv_to_id_fetch.keys()), known_cover_links)
    )

    if not volume_id and allow_skipping:
        cv_id_to_issue_count: Dict[int, int] = dict(cursor.execute("""
            SELECT v.comicvine_id, COUNT(i.id)
            FROM volumes v
            LEFT JOIN issues i
            ON v.id = i.volume_id
            WHERE v.last_cv_fetch <= ?
            GROUP BY v.id;
            """,
            (one_day_ago.timestamp(),)
        ))

        filtered_volume_datas = [
            v
            for v in volume_datas
            if cv_id_to_issue_count[v["comicvine_id"]] != v["issue_count"]
            # Do a fetch anyway if it hasn't been done for 30 days
            or cv_to_id_fetch[v["comicvine_id"]][1] <= thirty_days_ago.timestamp()
        ]

    cursor.executemany(
        """
        UPDATE volumes
        SET
            title = :title,
            alt_title = :alt_title,
            year = :year,
            publisher = :publisher,
            volume_number = :volume_number,
            description = :description,
            site_url = :site_url,
            last_cv_fetch = :last_cv_fetch
        WHERE id = :id;
        """,
        ({
            "title": vd["title"],
            "alt_title": (vd["aliases"] or [None])[0],
            "year": vd["year"],
            "publisher": vd["publisher"],
            "volume_number": vd["volume_number"],
            "description": vd["description"],
            "site_url": vd["site_url"],
            "last_cv_fetch": current_time.timestamp(),

            "id": cv_to_id_fetch[vd["comicvine_id"]][0]
        }
            for vd in volume_datas
        ))

    # Only covers that were downloaded: unchanged ones weren't, and a failed
    # download shouldn't replace a cover that is there with nothing.
    new_covers = [vd for vd in volume_datas if vd["cover"]]
    cursor.executemany(
        """
        UPDATE volumes_covers
        SET
            cover = :cover
        WHERE volume_id = :volume_id;
        """,
        ({
            "volume_id": cv_to_id_fetch[vd["comicvine_id"]][0],
            "cover": vd["cover"]
        }
            for vd in new_covers
        ))
    _record_cover_sources(cursor, (
        (cv_to_id_fetch[vd["comicvine_id"]][0], vd["cover_link"])
        for vd in new_covers
    ))

    commit()

    # Update issues
    issue_datas = run(cv.fetch_issues(
        tuple(vd["comicvine_id"] for vd in filtered_volume_datas)
    ))
    monitor_issues_volume_ids: Set[int] = set(first_of_subarrays(cursor.execute(
        "SELECT id FROM volumes WHERE monitor_new_issues = 1;"
    )))
    cursor.executemany(
        """
        INSERT INTO issues(
            volume_id,
            comicvine_id,
            issue_number,
            calculated_issue_number,
            title,
            date,
            description,
            monitored
        ) VALUES (
            :volume_id, :comicvine_id, :issue_number, :calculated_issue_number,
            :title, :date, :description, :monitored
        )
        ON CONFLICT(comicvine_id) DO
        UPDATE
        SET
            issue_number = :issue_number,
            calculated_issue_number = :calculated_issue_number,
            title = :title,
            date = :date,
            description = :description;
        """,
        ({
            "volume_id": cv_to_id_fetch[isd["volume_id"]][0],
            "comicvine_id": isd["comicvine_id"],
            "issue_number": isd["issue_number"],
            "calculated_issue_number": isd["calculated_issue_number"] or 0.0,
            "title": isd["title"],
            "date": isd["date"],
            "description": isd["description"],
            "monitored": cv_to_id_fetch[isd["volume_id"]][0] in monitor_issues_volume_ids
        }
            for isd in issue_datas
        ))

    commit()

    # Delete issues from DB that aren't found in response
    volume_issues_fetched: Dict[int, Set[int]] = {}
    for isd in issue_datas:
        (volume_issues_fetched
            .setdefault(isd["volume_id"], set())
            .add(isd["comicvine_id"]))

    for vd in filtered_volume_datas:
        if len(volume_issues_fetched.get(
            vd["comicvine_id"]
        ) or tuple()) != vd["issue_count"]:
            continue

        # All issues of the volume have been fetched, which is not guaranteed
        # because of rate limits.
        issue_cv_to_id = dict(cursor.execute("""
            SELECT i.comicvine_id, i.id
            FROM issues i
            INNER JOIN volumes v
            ON i.volume_id = v.id
            WHERE v.comicvine_id = ?;
            """,
            (vd["comicvine_id"],)
        ).fetchall())
        for issue_cv, issue_id in issue_cv_to_id.items():
            if issue_cv not in volume_issues_fetched[vd["comicvine_id"]]:
                # Issue is in database but not in response, so remove
                Issue(issue_id).delete()
                commit()

    # Refresh Special Version
    updated_special_versions = tuple(
        {
            "special_version": determine_special_version(
                cv_to_id_fetch[vd["comicvine_id"]][0]
            ),
            "id": cv_to_id_fetch[vd["comicvine_id"]][0]
        }
        for vd in volume_datas
    )
    cursor.executemany("""
        UPDATE volumes
        SET special_version = :special_version
        WHERE id = :id AND special_version_locked = 0;
        """,
        updated_special_versions
    )

    commit()

    return


def _scan_volume_files(
    volume_id: Union[int, None],
    update_websocket: bool
) -> None:
    """Scan the files of one volume, or of every volume in the library.
    See `refresh_and_scan()`."""
    if volume_id:
        scan_files(volume_id, update_websocket=update_websocket)
        return

    v_ids = [
        (v_id, [], False, update_websocket)
        for v_id in first_of_subarrays(get_db().execute(
            "SELECT id FROM volumes;"
        ))
    ]
    total_count = len(v_ids)

    if not total_count:
        return

    with PortablePool(max_processes=min(
        Constants.DB_MAX_CONCURRENT_CONNECTIONS,
        total_count
    )) as pool:
        if update_websocket:
            ws = WebSocket()
            for idx, _ in enumerate(
                pool.istarmap_unordered(scan_files, v_ids)
            ):
                ws.emit(TaskStatusEvent(
                    f'Scanned files for volume {idx + 1}/{total_count}'
                ))

        else:
            pool.starmap(scan_files, v_ids)

    FilesDB.delete_unmatched_files()

    return


def delete_issue_file(file_id: int) -> None:
    """Delete a file from the library and remove it from the filesystem.

    Args:
        file_id (int): The ID of the file to delete.
    """
    file_data = FilesDB.fetch(file_id=file_id)[0]
    volume_id = FilesDB.volume_of_file(file_data["filepath"])
    unmonitor_deleted_issues = Settings().sv.unmonitor_deleted_issues and volume_id

    if volume_id:
        vf = Library.get_volume(volume_id).vd.folder
        delete_file_folder(file_data["filepath"])
        delete_empty_parent_folders(dirname(file_data["filepath"]), vf)
    else:
        delete_file_folder(file_data["filepath"])

    cursor = get_db()
    not_downloaded_issues: List[int] = first_of_subarrays(cursor.execute("""
        WITH matched_file_counts AS (
            SELECT
                issue_id,
                COUNT(file_id) AS matched_file_count
            FROM issues_files
            WHERE issue_id IN (
                SELECT issue_id
                FROM issues_files
                WHERE file_id = ?
            )
            GROUP BY issue_id
        )
        SELECT issue_id
        FROM matched_file_counts
        WHERE matched_file_count = 1;
        """,
        (file_id,)
    ))

    if volume_id:
        WebSocket().emit(DownloadedStatusEvent(
            volume_id,
            not_downloaded_issues=not_downloaded_issues
        ))

    if unmonitor_deleted_issues:
        cursor.executemany(
            "UPDATE issues SET monitored = 0 WHERE id = ?;",
            ((i,) for i in not_downloaded_issues)
        )

    FilesDB.delete_file(file_id)

    return
