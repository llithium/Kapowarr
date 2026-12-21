import random
import sqlite3
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask

from backend.base.definitions import (LibraryFilter, LibrarySorting,
                                      SpecialVersion)
from backend.features.library_import import _find_existing_volume_match
from backend.implementations.file_matching import get_file_matching
from backend.implementations.matching import match_title
from backend.implementations.volumes import Library
from backend.internals.db import (DB_SCHEMA, KapowarrCursor,
                                  setup_db_adapters_and_converters)
from frontend.api import api

# The library query before it was rewritten with GROUP BY, kept as the
# reference the new query has to agree with.
OLD_SORTS = {
    LibrarySorting.RECENTLY_RELEASED:
        "(SELECT MAX(date) FROM vol_issues) DESC, title, year, volume_number"
}
OLD_LIBRARY_QUERY = """
    WITH
        vol_issues AS (
            SELECT id, monitored, date
            FROM issues
            WHERE volume_id = volumes.id
        ),
        issues_to_files AS (
            SELECT issue_id, monitored, f.id, size
            FROM issues i
            INNER JOIN issues_files if
            INNER JOIN files f
            ON i.id = if.issue_id
                AND if.file_id = f.id
            WHERE volume_id = volumes.id
        )
    SELECT
        id, comicvine_id,
        title, year, publisher,
        volume_number, description,
        monitored, monitor_new_issues,
        folder,
        (SELECT COUNT(id) FROM vol_issues) AS issue_count,
        (SELECT COUNT(id) FROM vol_issues WHERE monitored = 1)
            AS issue_count_monitored,
        (SELECT COUNT(DISTINCT issue_id) FROM issues_to_files)
            AS issues_downloaded,
        (SELECT COUNT(DISTINCT issue_id) FROM issues_to_files
            WHERE monitored = 1) AS issues_downloaded_monitored,
        (SELECT SUM(size) FROM (SELECT DISTINCT id, size FROM issues_to_files))
            AS total_size
    FROM volumes
    {filter}
    ORDER BY {sort};
"""


class LibraryListQuery(unittest.TestCase):
    def setUp(self):
        setup_db_adapters_and_converters()
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.executescript(DB_SCHEMA)
        self.cursor = self.db.cursor(factory=KapowarrCursor)

        rng = random.Random(7)
        issue_id = file_id = 0
        for volume_id in range(1, 41):
            self.db.execute(
                'INSERT INTO volumes(id, comicvine_id, title, year, publisher, '
                'volume_number, root_folder, folder, monitored, last_cv_fetch) '
                'VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)',
                (
                    volume_id, 1000 + volume_id, f'Series {volume_id:03}',
                    rng.choice([None, 1990, 2005, 2020]),
                    rng.choice([None, 'Marvel', 'DC Comics']),
                    rng.randint(1, 3), f'/comics/{volume_id}',
                    rng.random() < .5, volume_id * 10
                )
            )
            # Some volumes have no issues, some no files.
            for number in range(rng.choice([0, 1, 3, 8])):
                issue_id += 1
                self.db.execute(
                    'INSERT INTO issues(id, volume_id, comicvine_id, '
                    'issue_number, calculated_issue_number, date, monitored) '
                    'VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (
                        issue_id, volume_id, issue_id, str(number), number,
                        f'20{rng.randint(10, 24)}-0{rng.randint(1, 9)}-01',
                        rng.random() < .5
                    )
                )
                if rng.random() < .6:
                    file_id += 1
                    self.db.execute(
                        'INSERT INTO files VALUES (?, ?, ?)',
                        (file_id, f'/comics/{volume_id}/{number}.cbz',
                         rng.randint(1, 10_000))
                    )
                    self.db.execute(
                        'INSERT INTO issues_files(file_id, issue_id) '
                        'VALUES (?, ?)', (file_id, issue_id)
                    )
            # A file that covers two issues (an issue range) is counted once
            # in the size, but both issues count as having a file.
            if volume_id % 5 == 0 and issue_id >= 2:
                file_id += 1
                self.db.execute(
                    'INSERT INTO files VALUES (?, ?, 500)',
                    (file_id, f'/comics/{volume_id}/range.cbz')
                )
                self.db.executemany(
                    'INSERT OR IGNORE INTO issues_files(file_id, issue_id) '
                    'VALUES (?, ?)',
                    [(file_id, issue_id), (file_id, issue_id - 1)]
                )

    def tearDown(self):
        self.db.close()

    def old_query(self, sort, filter):
        return [
            dict(row)
            for row in self.db.execute(OLD_LIBRARY_QUERY.format(
                filter=filter.value if filter else '',
                sort=OLD_SORTS.get(sort, sort.value)
            ))
        ]

    def test_matches_old_query_for_every_sort_and_filter(self):
        with patch(
            'backend.implementations.volumes.get_db', return_value=self.cursor
        ):
            for sort in LibrarySorting:
                for filter in (None, *LibraryFilter):
                    with self.subTest(sort=sort, filter=filter):
                        result = Library.get_public_volumes(sort, filter)
                        for volume in result:
                            self.assertEqual(
                                volume.pop('last_cv_fetch'), volume['id'] * 10
                            )
                            # No recorded cover source: falls back to the
                            # last metadata fetch.
                            self.assertEqual(
                                volume.pop('cover_version'), volume['id'] * 10
                            )
                        self.assertEqual(result, self.old_query(sort, filter))

    def test_descriptions_can_be_left_out(self):
        with patch(
            'backend.implementations.volumes.get_db', return_value=self.cursor
        ):
            with_description = Library.get_public_volumes()
            without = Library.get_public_volumes(include_description=False)
            searched = Library.search('series', include_description=False)

        self.assertIn('description', with_description[0])
        self.assertNotIn('description', without[0])
        self.assertNotIn('description', searched[0])
        for volume in with_description:
            del volume['description']
        self.assertEqual(with_description, without)
        self.assertEqual(searched, without)

    def test_new_indexes_exist(self):
        indexes = {
            row[0] for row in
            self.db.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        self.assertIn('volumes_comicvine_id_index', indexes)
        self.assertIn('volume_files_volume_id_index', indexes)


class ImportMatchingUsesLoadedVolumes(unittest.TestCase):
    def test_only_candidates_are_read_from_the_database(self):
        def volume_data(volume_id, title):
            return SimpleNamespace(
                id=volume_id, comicvine_id=500 + volume_id, title=title,
                alt_title=None, year=2016, volume_number=1,
                publisher='DC Comics', site_url='',
                special_version=SpecialVersion.NORMAL
            )

        existing = {
            volume_id: volume_data(volume_id, f'Other Series {volume_id}')
            for volume_id in range(1, 200)
        }
        existing[200] = volume_data(200, 'Batman')
        issue = SimpleNamespace(
            comicvine_id=1, calculated_issue_number=1.0, date='2016-06-01'
        )
        files = {
            '/imports/Batman 001 (2016).cbz': {
                'series': 'Batman', 'year': 2016, 'volume_number': 1,
                'special_version': None, 'issue_number': 1.0, 'annual': False
            }
        }

        with patch(
            'backend.features.library_import.Library.get_volume',
            return_value=SimpleNamespace(get_issues=lambda **_: [issue])
        ) as get_volume:
            result = _find_existing_volume_match(
                files, {}, list(existing), existing
            )

        self.assertEqual(result['already_added'], 200)
        # Only the one volume whose title matched was looked up for issues.
        get_volume.assert_called_once_with(200)


class ManualMatchWithoutFolder(unittest.TestCase):
    def test_missing_volume_folder_lists_no_files(self):
        db = sqlite3.connect(':memory:')
        db.executescript(DB_SCHEMA)
        db.execute(
            "INSERT INTO volumes(id, comicvine_id, title, root_folder, folder) "
            "VALUES (1, 1, 'Gone', 1, '/nowhere/that/exists')"
        )
        cursor = db.cursor(factory=KapowarrCursor)
        with patch(
            'backend.implementations.file_matching.get_db', return_value=cursor
        ):
            self.assertEqual(get_file_matching(1), [])
        db.close()


class TitleMatching(unittest.TestCase):
    def test_cached_cleaning_gives_same_answers(self):
        cases = [
            ('The Amazing Spider-Man', 'Amazing Spider-Man', False, True),
            ('Batman & Robin', 'Batman and Robin', False, True),
            ('Batman: Year One', 'batman year one', False, True),
            ('Saga', 'Sagas', False, False),
            ('The Batman & Robin Adventures', 'batman robin', True, True),
            ('Æon Flux', 'aeon flux', False, True),
        ]
        for _ in range(2):
            for title1, title2, contains, expected in cases:
                self.assertEqual(
                    match_title(title1, title2, allow_contains=contains),
                    expected,
                    (title1, title2)
                )


class CoverCaching(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(api, url_prefix='/api')
        self.client = app.test_client()
        self.volume = SimpleNamespace(
            get_cover=lambda: BytesIO(b'\xff\xd8 cover bytes')
        )

    def get(self, url, headers=None):
        with patch('frontend.api.extract_key'), \
                patch('frontend.api.Library.get_volume',
                      return_value=self.volume):
            return self.client.get(url, headers=headers or {})

    def test_versioned_cover_is_kept_long_and_privately(self):
        response = self.get('/api/volumes/3/cover?api_key=k&v=1700000000')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b'\xff\xd8 cover bytes')
        self.assertTrue(response.cache_control.private)
        self.assertFalse(response.cache_control.public)
        self.assertEqual(response.cache_control.max_age, 2_592_000)
        self.assertIsNotNone(response.get_etag()[0])

    def test_unversioned_cover_is_kept_for_an_hour(self):
        response = self.get('/api/volumes/3/cover?api_key=k')
        self.assertEqual(response.cache_control.max_age, 3600)

    def test_unchanged_cover_answers_not_modified(self):
        etag = self.get('/api/volumes/3/cover?api_key=k').get_etag()[0]
        response = self.get(
            '/api/volumes/3/cover?api_key=k',
            headers={'If-None-Match': f'"{etag}"'}
        )
        self.assertEqual(response.status_code, 304)
        self.assertEqual(response.data, b'')


if __name__ == '__main__':
    unittest.main()
