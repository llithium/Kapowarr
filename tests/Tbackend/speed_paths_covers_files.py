import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

from backend.base.definitions import SpecialVersion
from backend.implementations.comicvine import ComicVine
from backend.implementations.volumes import Library, _refresh_metadata
from backend.internals.db import (DB_SCHEMA, KapowarrCursor,
                                  setup_db_adapters_and_converters)
from backend.internals.db_models import FilesDB


def memory_db():
    setup_db_adapters_and_converters()
    db = sqlite3.connect(':memory:', detect_types=sqlite3.PARSE_DECLTYPES)
    db.row_factory = sqlite3.Row
    db.executescript(DB_SCHEMA)
    db.execute("INSERT INTO root_folders VALUES (1, '/comics')")
    return db, db.cursor(factory=KapowarrCursor)


class UnmatchedFileCleanup(unittest.TestCase):
    def setUp(self):
        self.db, self.cursor = memory_db()
        self.db.execute(
            "INSERT INTO volumes(id, comicvine_id, title, root_folder) "
            "VALUES (1, 1, 'Saga', 1)"
        )
        self.db.execute(
            "INSERT INTO issues(id, volume_id, comicvine_id, issue_number, "
            "calculated_issue_number) VALUES (1, 1, 1, '1', 1)"
        )
        self.db.executemany(
            'INSERT INTO files VALUES (?, ?, 1)',
            [(1, '/a.cbz'), (2, '/b.cbz'), (3, '/c.cbz'), (4, '/cover.jpg')]
        )
        self.db.execute('INSERT INTO issues_files VALUES (1, 1, 0)')
        self.db.execute(
            "INSERT INTO volume_files VALUES (4, 1, 'cover', 0)"
        )

    def tearDown(self):
        self.db.close()

    def files(self):
        return [r[0] for r in self.db.execute('SELECT id FROM files ORDER BY id')]

    def test_only_the_given_files_are_checked(self):
        with patch('backend.internals.db_models.get_db', return_value=self.cursor):
            FilesDB.delete_unmatched_files([1, 2, 4])
            # 2 had no match; 3 has none either but wasn't asked about.
            self.assertEqual(self.files(), [1, 3, 4])
            FilesDB.delete_unmatched_files([])
            self.assertEqual(self.files(), [1, 3, 4])
            FilesDB.delete_unmatched_files()
            self.assertEqual(self.files(), [1, 4])


class CoverDownloads(unittest.TestCase):
    def test_unchanged_covers_are_not_downloaded(self):
        volumes = [
            {'comicvine_id': 1, 'cover_link': 'https://cv/1-new.jpg'},
            {'comicvine_id': 2, 'cover_link': 'https://cv/2.jpg'},
        ]
        session = AsyncMock()
        session.__aenter__.return_value = session
        session.get_content = AsyncMock(return_value=b'image')

        with patch(
            'backend.implementations.comicvine.AsyncSession',
            return_value=session
        ), patch.object(
            ComicVine, '_ComicVine__call_api',
            AsyncMock(return_value={'results': volumes})
        ), patch.object(
            ComicVine, '_ComicVine__format_volume_output',
            side_effect=lambda v: dict(v)
        ), patch.object(ComicVine, '__init__', return_value=None):
            import asyncio
            result = asyncio.run(ComicVine().fetch_volumes(
                (1, 2), {1: 'https://cv/1-old.jpg', 2: 'https://cv/2.jpg'}
            ))

        session.get_content.assert_awaited_once_with(
            'https://cv/1-new.jpg', quiet_fail=True
        )
        self.assertEqual(
            {v['comicvine_id']: v['cover'] for v in result},
            {1: b'image', 2: None}
        )


class RefreshKeepsCovers(unittest.TestCase):
    def setUp(self):
        self.db, self.cursor = memory_db()
        for volume_id in (1, 2, 3):
            self.db.execute(
                "INSERT INTO volumes(id, comicvine_id, title, root_folder, "
                "last_cv_fetch) VALUES (?, ?, 'Saga', 1, 0)",
                (volume_id, 100 + volume_id)
            )
            self.db.execute(
                'INSERT INTO volumes_covers VALUES (?, ?)',
                (volume_id, f'old {volume_id}'.encode())
            )
        self.db.execute(
            "INSERT INTO volume_cover_sources VALUES (2, 'https://cv/2.jpg', 5)"
        )

    def tearDown(self):
        self.db.close()

    def test_refresh_stores_only_new_covers(self):
        def volume(cv_id, link, cover):
            return {
                'comicvine_id': cv_id, 'title': 'Saga', 'aliases': [],
                'year': 2012, 'publisher': 'Image', 'volume_number': 1,
                'description': '', 'site_url': '', 'issue_count': 0,
                'cover_link': link, 'cover': cover
            }

        cv = AsyncMock()
        # 1: new cover downloaded. 2: unchanged link, so not downloaded.
        # 3: download failed.
        cv.fetch_volumes = AsyncMock(return_value=[
            volume(101, 'https://cv/1.jpg', b'new 1'),
            volume(102, 'https://cv/2.jpg', None),
            volume(103, 'https://cv/3.jpg', None),
        ])
        cv.fetch_issues = AsyncMock(return_value=[])

        with patch('backend.implementations.volumes.get_db', return_value=self.cursor), \
                patch('backend.implementations.volumes.commit'), \
                patch('backend.implementations.volumes.ComicVine', return_value=cv), \
                patch('backend.implementations.volumes.determine_special_version',
                      return_value=SpecialVersion.NORMAL):
            _refresh_metadata(None, allow_skipping=False)

            self.assertEqual(
                cv.fetch_volumes.await_args.args[1], {102: 'https://cv/2.jpg'}
            )
            covers = dict(self.db.execute('SELECT volume_id, cover FROM volumes_covers'))
            self.assertEqual(covers, {1: b'new 1', 2: b'old 2', 3: b'old 3'})

            sources = {
                r[0]: (r[1], r[2]) for r in
                self.db.execute('SELECT * FROM volume_cover_sources')
            }
            self.assertEqual(sources[1][0], 'https://cv/1.jpg')
            self.assertGreater(sources[1][1], 5)
            self.assertEqual(sources[2], ('https://cv/2.jpg', 5))
            self.assertNotIn(3, sources)

            # The cover version only moves for the volume whose cover changed.
            versions = {
                v['id']: v['cover_version']
                for v in Library.get_public_volumes()
            }
            last_fetch = dict(self.db.execute('SELECT id, last_cv_fetch FROM volumes'))
            self.assertEqual(versions[1], sources[1][1])
            self.assertEqual(versions[2], 5)
            self.assertEqual(versions[3], last_fetch[3])


class SearchByComicVineId(unittest.TestCase):
    def test_cv_search_only_counts_that_volume(self):
        db, cursor = memory_db()
        db.executemany(
            "INSERT INTO volumes(id, comicvine_id, title, root_folder) "
            "VALUES (?, ?, ?, 1)",
            [(1, 796, 'Batman'), (2, 797, 'Saga')]
        )
        statements = []
        db.set_trace_callback(statements.append)
        with patch('backend.implementations.volumes.get_db', return_value=cursor):
            result = Library.search('cv:796')
            self.assertEqual([v['id'] for v in result], [1])
            self.assertEqual(Library.search('cv:5'), [])
        self.assertTrue(any('volume_id IN (1)' in s for s in statements))
        db.close()


if __name__ == '__main__':
    unittest.main()
