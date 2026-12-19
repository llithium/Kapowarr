import unittest
from os import makedirs
from os.path import exists, join
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from flask import Flask

from backend.base.custom_exceptions import FolderNotFound, InvalidKeyValue
from backend.base.definitions import AutoDownloadMode
from backend.base.helpers import Singleton
from backend.features import post_processing
from backend.features.post_processing import (PostProcessor,
                                              PostProcessorTorrentsCopy)
from backend.implementations.tagging_folder import (clear_awaiting_tagging,
                                                    get_awaiting_tagging,
                                                    mark_awaiting_tagging,
                                                    place_in_tagging_folder)
from backend.implementations.volumes import Volume
from backend.internals.db import (DBConnection, DBConnectionManager,
                                  close_db, commit, get_db, set_db_location,
                                  setup_db)
from backend.internals.settings import Settings


class TaggingFolderTest(unittest.TestCase):
    """Finished downloads can go to a folder to tag before the library."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.tagging = join(self.tmp.name, 'Comics', '_To tag')
        self.downloads = join(self.tmp.name, 'downloads')
        makedirs(self.tagging)
        makedirs(self.downloads)
        self._clear_singletons()
        self.app = Flask('tagging-folder')
        self.app.teardown_appcontext(close_db)
        self.previous_db = DBConnection.default_file
        db_folder = join(self.tmp.name, 'db')
        makedirs(db_folder)
        set_db_location(db_folder)
        self.ctx = self.app.app_context()
        self.ctx.push()
        setup_db()
        Settings().update({'download_folder': self.downloads})

        cursor = get_db()
        cursor.execute(
            "INSERT INTO root_folders(id, folder) VALUES (1, ?);",
            (join(self.tmp.name, 'Comics') + '/',)
        )
        cursor.execute(
            """
            INSERT INTO volumes(
                id, comicvine_id, title, year, publisher, volume_number,
                root_folder, folder, special_version
            ) VALUES (1, 1, 'Saga', 2012, 'Image', 1, 1, ?, NULL);
            """,
            (join(self.tmp.name, 'Comics', 'Saga'),)
        )
        for n in range(1, 6):
            cursor.execute(
                """
                INSERT INTO issues(
                    id, volume_id, comicvine_id, issue_number,
                    calculated_issue_number, monitored
                ) VALUES (?, 1, ?, ?, ?, 1);
                """,
                (n, n, str(n), float(n))
            )
        commit()

    def tearDown(self):
        self.ctx.pop()
        DBConnectionManager.close_connection_of_thread()
        DBConnection.default_file = self.previous_db
        self.tmp.cleanup()
        self._clear_singletons()

    @staticmethod
    def _clear_singletons():
        for key in list(Singleton._instances):
            if key.endswith(('.RootFolders', '.Settings')):
                del Singleton._instances[key]

    def _download(self, name='Saga (2012) Volume 01 Issue 002.cbz',
                  covered=2.0):
        path = join(self.downloads, name)
        with open(path, 'wb') as f:
            f.write(b'comic')
        return SimpleNamespace(
            id=1, files=[path], volume_id=1, issue_id=None,
            covered_issues=covered
        )

    def test_setting_must_be_an_existing_folder_outside_downloads(self):
        Settings().update({'tagging_folder': self.tagging})
        self.assertEqual(Settings().sv.tagging_folder, self.tagging + '/')
        with self.assertRaises(FolderNotFound):
            Settings().update({'tagging_folder': join(self.tmp.name, 'nope')})
        with self.assertRaises(InvalidKeyValue):
            Settings().update({'tagging_folder': self.downloads})
        Settings().update({'tagging_folder': ''})
        self.assertEqual(Settings().sv.tagging_folder, '')

    def test_finished_download_goes_to_the_tagging_folder(self):
        Settings().update({'tagging_folder': self.tagging})
        download = self._download()
        actions = PostProcessor.actions_success_tagging
        self.assertIn(post_processing.move_to_tagging_folder, actions)
        self.assertNotIn(post_processing.add_file_to_database, actions)
        PostProcessor.actions_success_tagging = [
            post_processing.move_to_tagging_folder
        ]
        try:
            PostProcessor.success(download)
        finally:
            PostProcessor.actions_success_tagging = actions
        target = join(self.tagging, 'Saga (2012) Volume 01 Issue 002.cbz')
        self.assertTrue(exists(target))
        self.assertEqual(download.files, [target])
        self.assertEqual(get_awaiting_tagging(1), {2})

    def test_without_the_setting_downloads_go_to_the_library(self):
        download = self._download()
        calls = []
        original = PostProcessor.actions_success
        PostProcessor.actions_success = [lambda d: calls.append('library')]
        try:
            PostProcessor.success(download)
        finally:
            PostProcessor.actions_success = original
        self.assertEqual(calls, ['library'])

    def test_same_name_gets_a_number(self):
        first = place_in_tagging_folder(
            self._download().files, self.tagging
        )
        second = place_in_tagging_folder(
            self._download().files, self.tagging
        )
        self.assertNotEqual(first, second)
        self.assertTrue(second[0].endswith('Issue 002 (2).cbz'))

    def test_seeding_torrents_are_copied(self):
        Settings().update({'tagging_folder': self.tagging})
        download = self._download()
        source = download.files[0]
        actions = PostProcessorTorrentsCopy.actions_seeding_tagging
        self.assertIn(post_processing.copy_to_tagging_folder, actions)
        PostProcessorTorrentsCopy.actions_seeding_tagging = [
            a for a in actions if a is not post_processing.add_to_history
        ]
        try:
            PostProcessorTorrentsCopy.seeding(download)
        finally:
            PostProcessorTorrentsCopy.actions_seeding_tagging = actions
        self.assertTrue(exists(source))
        self.assertEqual(download.files, [source])
        self.assertTrue(exists(join(
            self.tagging, 'Saga (2012) Volume 01 Issue 002.cbz'
        )))

    def test_issues_waiting_to_be_tagged_are_not_downloaded_again(self):
        volume = Volume(1)
        volume.set_auto_download(AutoDownloadMode.MISSING)
        mark_awaiting_tagging(1, (2.0, 3.0), join(self.tagging, 'x.cbz'))
        self.assertEqual(get_awaiting_tagging(1), {2, 3})
        self.assertEqual([i for i, _ in volume.get_open_issues()], [1, 4, 5])
        # Searches started by hand still include them
        self.assertEqual(
            [i for i, _ in volume.get_open_issues(monitored_only=False)],
            [1, 2, 3, 4, 5]
        )
        self.assertEqual(volume.get_public_data()['awaiting_tagging'], [2, 3])

    def test_waiting_ends_once_the_issue_has_a_file(self):
        mark_awaiting_tagging(1, 2.0, join(self.tagging, 'x.cbz'))
        file_id = get_db().execute(
            "INSERT INTO files(filepath, size) VALUES ('/c/2.cbz', 1);"
        ).lastrowid
        get_db().execute(
            "INSERT INTO issues_files(file_id, issue_id) VALUES (?, 2);",
            (file_id,)
        )
        self.assertEqual(get_awaiting_tagging(1), set())

    def test_waiting_expires(self):
        mark_awaiting_tagging(1, 2.0, join(self.tagging, 'x.cbz'))
        get_db().execute("UPDATE issues_awaiting_tagging SET added_at = 0;")
        self.assertEqual(get_awaiting_tagging(1), set())

    def test_whole_volume_downloads_mark_every_issue(self):
        mark_awaiting_tagging(1, None, join(self.tagging, 'tpb.cbz'))
        self.assertEqual(get_awaiting_tagging(1), {1, 2, 3, 4, 5})


    def test_clearing_one_issue_or_the_whole_series(self):
        mark_awaiting_tagging(1, None, join(self.tagging, 'tpb.cbz'))
        clear_awaiting_tagging(1, 3)
        self.assertEqual(get_awaiting_tagging(1), {1, 2, 4, 5})
        clear_awaiting_tagging(2)
        self.assertEqual(get_awaiting_tagging(1), {1, 2, 4, 5})
        clear_awaiting_tagging(1)
        self.assertEqual(get_awaiting_tagging(1), set())


if __name__ == '__main__':
    unittest.main()
