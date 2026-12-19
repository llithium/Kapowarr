import unittest
from os import makedirs
from os.path import join
from tempfile import TemporaryDirectory

from flask import Flask

from backend.base.definitions import AutoDownloadMode, MonitorScheme
from backend.base.helpers import Singleton
from backend.implementations.volumes import Volume
from backend.internals.db import (DBConnection, DBConnectionManager,
                                  close_db, commit, get_db, set_db_location,
                                  setup_db)


class AutoDownloadModeTest(unittest.TestCase):
    """One "Automatic downloads" setting per series replaces lining up the
    series flag, the new-issues flag and every issue's flag."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self._clear_singletons()
        self.app = Flask('auto-download-mode')
        self.app.teardown_appcontext(close_db)
        self.previous_db = DBConnection.default_file
        db_folder = join(self.tmp.name, 'db')
        makedirs(db_folder)
        set_db_location(db_folder)
        self.ctx = self.app.app_context()
        self.ctx.push()
        setup_db()

        cursor = get_db()
        cursor.execute(
            "INSERT INTO root_folders(id, folder) VALUES (1, ?);",
            (self.tmp.name + '/',)
        )
        cursor.execute(
            """
            INSERT INTO volumes(
                id, comicvine_id, title, year, publisher, volume_number,
                root_folder, folder, special_version, monitored,
                monitor_new_issues
            ) VALUES (1, 1, 'Saga', 2012, 'Image', 1, 1, ?, NULL, 0, 0);
            """,
            (join(self.tmp.name, 'Saga'),)
        )
        for n in range(1, 5):
            cursor.execute(
                """
                INSERT INTO issues(
                    id, volume_id, comicvine_id, issue_number,
                    calculated_issue_number, monitored
                ) VALUES (?, 1, ?, ?, ?, 0);
                """,
                (n, n, str(n), float(n))
            )
        # Issues 1 and 2 have files, 3 and 4 are missing
        for n in (1, 2):
            file_id = cursor.execute(
                "INSERT INTO files(filepath, size) VALUES (?, 1);",
                (join(self.tmp.name, 'Saga', f'{n}.cbz'),)
            ).lastrowid
            cursor.execute(
                "INSERT INTO issues_files(file_id, issue_id) VALUES (?, ?);",
                (file_id, n)
            )
        commit()
        self.volume = Volume(1)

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

    def _flags(self):
        cursor = get_db()
        volume = tuple(cursor.execute(
            "SELECT monitored, monitor_new_issues FROM volumes WHERE id = 1;"
        ).fetchone())
        issues = [
            r[0] for r in cursor.execute(
                "SELECT monitored FROM issues ORDER BY id;"
            )
        ]
        return volume, issues

    def _wanted(self):
        return [i for i, _ in self.volume.get_open_issues()]

    def test_new_volume_is_off(self):
        self.assertEqual(self.volume.get_auto_download(), AutoDownloadMode.OFF)

    def test_missing_wants_every_missing_issue(self):
        self.volume.set_auto_download(AutoDownloadMode.MISSING)
        self.assertEqual(
            self.volume.get_auto_download(), AutoDownloadMode.MISSING
        )
        self.assertEqual(self._flags(), ((1, 1), [0, 0, 1, 1]))
        self.assertEqual(self._wanted(), [3, 4])

    def test_missing_keeps_wanting_issues_that_lose_their_flag(self):
        self.volume.set_auto_download(AutoDownloadMode.MISSING)
        # E.g. "unmonitor deleted issues", or a new missing issue
        get_db().execute("UPDATE issues SET monitored = 0 WHERE id = 4;")
        self.assertEqual(self._wanted(), [3, 4])

    def test_new_only_wants_nothing_that_exists_yet(self):
        self.volume.set_auto_download(AutoDownloadMode.NEW)
        self.assertEqual(self.volume.get_auto_download(), AutoDownloadMode.NEW)
        self.assertEqual(self._flags(), ((1, 1), [0, 0, 0, 0]))
        self.assertEqual(self._wanted(), [])
        # A new issue that comes out gets monitored when it's added; the
        # mode stays "new issues only".
        get_db().execute(
            """
            INSERT INTO issues(
                id, volume_id, comicvine_id, issue_number,
                calculated_issue_number, monitored
            ) VALUES (5, 1, 5, '5', 5.0, 1);
            """
        )
        self.assertEqual(self.volume.get_auto_download(), AutoDownloadMode.NEW)
        self.assertEqual(self._wanted(), [5])

    def test_custom_uses_the_picked_issues(self):
        get_db().execute("UPDATE issues SET monitored = 1 WHERE id = 3;")
        self.volume.set_auto_download(AutoDownloadMode.CUSTOM)
        self.assertEqual(
            self.volume.get_auto_download(), AutoDownloadMode.CUSTOM
        )
        self.assertEqual(self._wanted(), [3])

    def test_off_keeps_the_picked_issues_for_later(self):
        get_db().execute("UPDATE issues SET monitored = 1 WHERE id = 3;")
        self.volume.set_auto_download(AutoDownloadMode.CUSTOM)
        self.volume.set_auto_download(AutoDownloadMode.OFF)
        self.assertEqual(self.volume.get_auto_download(), AutoDownloadMode.OFF)
        self.assertEqual(self._flags(), ((0, 0), [0, 0, 1, 0]))
        self.volume.set_auto_download(AutoDownloadMode.CUSTOM)
        self.assertEqual(self._wanted(), [3])

    def test_old_flags_are_read_as_a_mode(self):
        # Set up with upstream's controls: series monitored, new issues
        # monitored and every missing issue monitored.
        get_db().execute(
            "UPDATE volumes SET monitored = 1, monitor_new_issues = 1;"
        )
        self.volume.apply_monitor_scheme(MonitorScheme.ALL)
        self.assertEqual(
            self.volume.get_auto_download(), AutoDownloadMode.MISSING
        )
        self.volume.apply_monitor_scheme(MonitorScheme.NONE)
        self.assertEqual(
            self.volume.get_auto_download(), AutoDownloadMode.CUSTOM
        )

    def test_turning_monitoring_off_elsewhere_means_off(self):
        self.volume.set_auto_download(AutoDownloadMode.MISSING)
        self.volume.update({'monitored': False})
        self.assertEqual(self.volume.get_auto_download(), AutoDownloadMode.OFF)

    def test_public_data_includes_the_mode_and_wanted_issues(self):
        self.volume.set_auto_download(AutoDownloadMode.MISSING)
        data = self.volume.get_public_data()
        self.assertEqual(data['auto_download'], 'missing')
        self.assertEqual(data['wanted_issues'], [3, 4])

    def test_deleting_the_volume_removes_the_mode(self):
        self.volume.set_auto_download(AutoDownloadMode.MISSING)
        get_db().execute("DELETE FROM issues_files;")
        get_db().execute("DELETE FROM issues;")
        get_db().execute("DELETE FROM volumes WHERE id = 1;")
        self.assertEqual(get_db().execute(
            "SELECT COUNT(*) FROM volume_auto_download;"
        ).fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
