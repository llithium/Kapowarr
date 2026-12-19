# -*- coding: utf-8 -*-

from typing import Iterator, List

from backend.base.custom_exceptions import (InvalidKeyValue, KeyNotFound,
                                            RootFolderNotFound,
                                            VolumeDownloadedFor)
from backend.base.definitions import (AutoDownloadMode, MassEditorAction,
                                      MonitorScheme, SpecialVersion)
from backend.base.helpers import get_subclasses
from backend.base.logging import LOGGER
from backend.features.download_queue import DownloadHandler
from backend.features.search_full import auto_search
from backend.implementations.conversion import mass_convert
from backend.implementations.file_processing import (mass_set_file_date,
                                                     mass_set_ownership,
                                                     mass_set_permissions)
from backend.implementations.naming import mass_rename
from backend.implementations.root_folders import RootFolders
from backend.implementations.volumes import Volume, refresh_and_scan
from backend.internals.db import iter_commit
from backend.internals.server import MassEditorStatusEvent, WebSocket


def _iter_volumes_with_progress(action: MassEditorAction) -> Iterator[int]:
    """Yield volume IDs with progress events and a commit between operations."""
    ws = WebSocket()
    total_items = len(action.volume_ids)
    for item_index, volume_id in enumerate(iter_commit(action.volume_ids), 1):
        ws.emit(MassEditorStatusEvent(
            action.identifier, item_index, total_items
        ))
        yield volume_id


class MassEditorDelete(MassEditorAction):
    identifier = 'delete'

    def run(self, **kwargs) -> None:
        delete_volume_folder = kwargs.get('delete_folder', False)
        if not isinstance(delete_volume_folder, bool):
            raise InvalidKeyValue('delete_folder', delete_volume_folder)

        LOGGER.info(f'Using mass editor, deleting volumes: {self.volume_ids}')

        for volume_id in _iter_volumes_with_progress(self):
            try:
                Volume(volume_id).delete(delete_volume_folder)
            except VolumeDownloadedFor:
                continue

        return


class MassEditorRootFolder(MassEditorAction):
    identifier = 'root_folder'

    def run(self, **kwargs) -> None:
        root_folder_id = kwargs.get('root_folder_id')
        if root_folder_id is None:
            raise KeyNotFound('root_folder_id')
        if not isinstance(root_folder_id, int):
            raise InvalidKeyValue('root_folder_id', root_folder_id)
        # Raises RootFolderNotFound if ID is invalid
        if not RootFolders().is_id_valid(root_folder_id):
            raise RootFolderNotFound(root_folder_id)

        LOGGER.info(
            f'Using mass editor, settings root folder to {root_folder_id} for volumes: {self.volume_ids}'
        )

        for volume_id in _iter_volumes_with_progress(self):
            Volume(volume_id).change_root_folder(root_folder_id)

        return


class MassEditorRename(MassEditorAction):
    identifier = 'rename'

    def run(self, **kwargs) -> None:
        LOGGER.info(f'Using mass editor, renaming volumes: {self.volume_ids}')

        for volume_id in _iter_volumes_with_progress(self):
            mass_rename(volume_id)

        return


class MassEditorUpdate(MassEditorAction):
    identifier = 'update'

    def run(self, **kwargs) -> None:
        LOGGER.info(f'Using mass editor, updating volumes: {self.volume_ids}')

        for volume_id in _iter_volumes_with_progress(self):
            refresh_and_scan(volume_id)

        return


class MassEditorSearch(MassEditorAction):
    identifier = 'search'

    def run(self, **kwargs) -> None:
        LOGGER.info(
            f'Using mass editor, auto searching for volumes: {self.volume_ids}'
        )

        download_handler = DownloadHandler()
        for volume_id in _iter_volumes_with_progress(self):
            # The user picked these volumes, so search them even when they
            # are unmonitored.
            search_results = auto_search(volume_id, respect_monitoring=False)
            download_handler.add_multiple(
                (result['link'], volume_id, None, False)
                for result in search_results
            )

        return


class MassEditorConvert(MassEditorAction):
    identifier = 'convert'

    def run(self, **kwargs) -> None:
        LOGGER.info(
            f'Using mass editor, converting for volumes: {self.volume_ids}'
        )

        for volume_id in _iter_volumes_with_progress(self):
            mass_convert(volume_id)
        return


class MassEditorUnmonitor(MassEditorAction):
    identifier = 'unmonitor'

    def run(self, **kwargs) -> None:
        LOGGER.info(
            f'Using mass editor, unmonitoring volumes: {self.volume_ids}'
        )

        for volume_id in self.volume_ids:
            Volume(volume_id).update({'monitored': False})

        return


class MassEditorMonitor(MassEditorAction):
    identifier = 'monitor'

    def run(self, **kwargs) -> None:
        LOGGER.info(f'Using mass editor, monitoring volumes: {self.volume_ids}')

        for volume_id in self.volume_ids:
            Volume(volume_id).update({'monitored': True})

        return


class MassEditorMonitoringScheme(MassEditorAction):
    identifier = 'monitoring_scheme'

    def run(self, **kwargs) -> None:
        monitoring_scheme = kwargs.get('monitoring_scheme')
        if monitoring_scheme is None:
            raise KeyNotFound('monitoring_scheme')
        try:
            monitoring_scheme = MonitorScheme(monitoring_scheme)
        except ValueError:
            raise InvalidKeyValue('monitoring_scheme', monitoring_scheme)

        LOGGER.info(
            f'Using mass editor, applying monitoring scheme "{monitoring_scheme.value}" for volumes: {self.volume_ids}'
        )

        for volume_id in self.volume_ids:
            Volume(volume_id).apply_monitor_scheme(monitoring_scheme)

        return


class MassEditorAutoDownload(MassEditorAction):
    identifier = 'auto_download'

    def run(self, **kwargs) -> None:
        mode = kwargs.get('auto_download')
        if mode is None:
            raise KeyNotFound('auto_download')
        try:
            mode = AutoDownloadMode(mode)
        except ValueError:
            raise InvalidKeyValue('auto_download', mode)

        LOGGER.info(
            'Using mass editor, setting automatic downloads to "%s" for '
            'volumes: %s',
            mode.value, self.volume_ids
        )

        for volume_id in self.volume_ids:
            Volume(volume_id).set_auto_download(mode)

        return


class MassEditorSpecialVersion(MassEditorAction):
    identifier = 'special_version'

    EDITABLE = (
        SpecialVersion.NORMAL,
        SpecialVersion.TPB,
        SpecialVersion.ONE_SHOT,
        SpecialVersion.HARD_COVER,
        SpecialVersion.OMNIBUS,
        SpecialVersion.VOLUME_AS_ISSUE
    )

    def run(self, **kwargs) -> None:
        if 'special_version' not in kwargs:
            raise KeyNotFound('special_version')
        value = kwargs['special_version']

        if value == 'auto':
            # Let Kapowarr detect the edition again on the next refresh.
            changes = {'special_version_locked': False}
        else:
            try:
                special_version = SpecialVersion(value or None)
            except ValueError:
                raise InvalidKeyValue('special_version', value)
            if special_version not in self.EDITABLE:
                raise InvalidKeyValue('special_version', value)
            changes = {
                'special_version_locked': True,
                'special_version': special_version
            }

        LOGGER.info(
            f'Using mass editor, setting edition to "{value}" for volumes: {self.volume_ids}'
        )

        for volume_id in self.volume_ids:
            Volume(volume_id).update(changes)

        return


class MassEditorFileDate(MassEditorAction):
    identifier = 'file_date'

    def run(self, **kwargs) -> None:
        LOGGER.info(
            f'Using mass editor, setting the file dates of volumes: {self.volume_ids}'
        )

        for volume_id in self.volume_ids:
            mass_set_file_date(volume_id)

        return


class MassEditorFilePermissions(MassEditorAction):
    identifier = 'file_permissions'

    def run(self, **kwargs) -> None:
        LOGGER.info(
            f'Using mass editor, setting the file permissions of volumes: {self.volume_ids}'
        )

        for volume_id in self.volume_ids:
            mass_set_permissions(volume_id)

        return


class MassEditorFileOwnership(MassEditorAction):
    identifier = 'file_ownership'

    def run(self, **kwargs) -> None:
        LOGGER.info(
            f'Using mass editor, setting the file ownership of volumes: {self.volume_ids}'
        )

        for volume_id in self.volume_ids:
            mass_set_ownership(volume_id)

        return


def run_mass_editor_action(
    action: str,
    volume_ids: List[int],
    **kwargs
) -> None:
    """Run a mass editor action.

    Args:
        action (str): The action to run.
        volume_ids (List[int]): The volume IDs to run the action on.
        **kwargs (Dict[str, Any]): The arguments to pass to the action.

    Raises:
        InvalidKeyValue: If the action or any argument is not valid.
    """
    for ActionClass in get_subclasses(MassEditorAction):
        if ActionClass.identifier == action:
            break
    else:
        raise InvalidKeyValue('action', action)

    ActionClass(volume_ids).run(**kwargs)
    return
