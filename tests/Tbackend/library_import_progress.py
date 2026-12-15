import unittest
from os import makedirs
from os.path import join
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from types import SimpleNamespace

from backend.base.custom_exceptions import VolumeAlreadyAdded
from backend.features.library_import import (import_library,
                                             propose_library_import)
from backend.features.library_import_progress import (SCAN_STEPS,
                                                      LibraryImportProgress,
                                                      clean_progress_id,
                                                      library_import_progress)


class ProgressTracker(unittest.TestCase):
    def setUp(self):
        self.progress = LibraryImportProgress()
        self.progress.start('scan', SCAN_STEPS, 'abc')

    def statuses(self):
        return [s['status'] for s in self.progress.snapshot()['steps']]

    def test_unknown_or_stale_id_waits(self):
        self.assertEqual(
            LibraryImportProgress().snapshot('abc')['state'], 'waiting'
        )
        self.assertEqual(self.progress.snapshot('other')['state'], 'waiting')
        self.assertEqual(self.progress.snapshot('abc')['state'], 'running')

    def test_beginning_a_step_closes_earlier_ones(self):
        self.progress.begin('find')
        self.progress.begin('existing', total=4)
        self.assertEqual(
            self.statuses(),
            ['done', 'skipped', 'active', 'pending', 'pending']
        )

    def test_counts_fraction_and_current(self):
        self.progress.begin('read', total=200, unit='files')
        self.progress.update(
            'read', done=50, detail='50 of 200 checked', current='A/b.cbz'
        )
        snapshot = self.progress.snapshot('abc')
        step = snapshot['steps'][1]
        self.assertEqual((step['done'], step['total']), (50, 200))
        self.assertEqual(step['unit'], 'files')
        self.assertEqual(step['fraction'], 0.25)
        self.assertEqual(step['detail'], '50 of 200 checked')
        self.assertEqual(snapshot['current'], 'A/b.cbz')
        self.assertIsNone(snapshot['current_label'])

        # An explicit fraction wins over done/total
        self.progress.update('read', fraction=0.9)
        self.assertEqual(self.progress.snapshot()['steps'][1]['fraction'], 0.9)

    def test_unknown_total_has_no_fraction(self):
        self.progress.begin('find')
        self.assertIsNone(self.progress.snapshot()['steps'][0]['fraction'])

    def test_finish_closes_open_steps(self):
        self.progress.begin('read', total=10)
        self.progress.update('read', done=3)
        self.progress.notice('Rate limited')
        self.progress.notice('Rate limited')
        self.progress.finish()
        snapshot = self.progress.snapshot('abc')
        self.assertEqual(snapshot['state'], 'finished')
        self.assertEqual(
            self.statuses(),
            ['skipped', 'done', 'skipped', 'skipped', 'skipped']
        )
        self.assertEqual(snapshot['steps'][1]['done'], 10)
        self.assertEqual(snapshot['notices'], ['Rate limited'])
        self.assertIsNone(snapshot['current'])

    def test_failure_is_reported(self):
        self.progress.finish(error='InvalidComicVineApiKey')
        snapshot = self.progress.snapshot('abc')
        self.assertEqual(snapshot['state'], 'failed')
        self.assertEqual(snapshot['error'], 'InvalidComicVineApiKey')

    def test_eta_needs_time_and_progress(self):
        with patch(
            'backend.features.library_import_progress.monotonic',
            return_value=100.0
        ):
            self.progress.begin('read', total=100)
        with patch(
            'backend.features.library_import_progress.monotonic',
            return_value=101.0
        ):
            self.progress.update('read', done=50)
            # Too early to guess
            self.assertIsNone(self.progress.snapshot()['steps'][1]['eta'])
        with patch(
            'backend.features.library_import_progress.monotonic',
            return_value=110.0
        ):
            # Half done in 10 seconds, so about 10 seconds left
            self.assertEqual(self.progress.snapshot()['steps'][1]['eta'], 10)

    def test_new_total_starts_a_new_eta_phase(self):
        with patch(
            'backend.features.library_import_progress.monotonic',
            return_value=0.0
        ):
            self.progress.begin('comicvine')
            self.progress.update('comicvine', done=0, total=2)
        with patch(
            'backend.features.library_import_progress.monotonic',
            return_value=50.0
        ):
            self.progress.update('comicvine', done=2, total=2)
            self.progress.update('comicvine', done=0, total=10)
        with patch(
            'backend.features.library_import_progress.monotonic',
            return_value=60.0
        ):
            self.progress.update('comicvine', done=5)
            # 5 of 10 in the 10 seconds since this phase began
            self.assertEqual(
                self.progress.snapshot()['steps'][3]['eta'], 10
            )

    def test_progress_id_is_sanitised(self):
        self.assertEqual(clean_progress_id('li-abc_123'), 'li-abc_123')
        self.assertIsNone(clean_progress_id('<script>'))
        self.assertIsNone(clean_progress_id(''))
        self.assertIsNone(clean_progress_id(None))
        self.assertEqual(len(clean_progress_id('a' * 200) or ''), 64)


class ScanReportsProgress(unittest.TestCase):
    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        self.root = self.temp_dir.name
        self.files = []
        for series in ('Saga (2012)', 'Paper Girls (2015)'):
            folder = join(self.root, 'Image', series)
            makedirs(folder)
            for number in (1, 2):
                filepath = join(folder, f'{series} Issue {number:03}.cbz')
                with open(filepath, 'wb') as comic:
                    comic.write(b'comic')
                self.files.append(filepath)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_scan_walks_through_every_step(self):
        seen_reads = []

        def read_comicinfo(filepath, sources=None):
            seen_reads.append(
                library_import_progress.snapshot('scan-1')['current']
            )
            return None

        def filenames_to_cvs(groups, only_english, on_search=None):
            titles = sorted({
                next(iter(files.values()))['series'].lower()
                for files in groups.values()
            })
            on_search(0, len(titles), '')
            for index, title in enumerate(titles):
                on_search(index + 1, len(titles), title)
            return {
                number: {'id': None, 'title': None,
                         'issue_count': None, 'link': None}
                for number in groups
            }

        comicvine = Mock()
        comicvine.filenames_to_cvs = AsyncMock(side_effect=filenames_to_cvs)

        with patch(
            'backend.features.library_import.RootFolders.get_folder_list',
            return_value=[self.root]
        ), patch(
            'backend.features.library_import.FilesDB.fetch', return_value=[]
        ), patch(
            'backend.features.library_import.Library.get_all_volume_data',
            return_value={}
        ), patch(
            'backend.features.library_import.read_comicinfo',
            side_effect=read_comicinfo
        ), patch(
            'backend.features.library_import.match_comicinfo_ids',
            new=AsyncMock(return_value={})
        ), patch(
            'backend.features.library_import.ComicVine',
            return_value=comicvine
        ), patch(
            'backend.features.library_import.comicvine_cooldown_remaining',
            return_value=300.0
        ):
            result = propose_library_import(progress_id='scan-1')

        self.assertEqual(len(result), 4)

        # The file being read is shown, relative to the root folder
        self.assertIn(join('Image', 'Saga (2012)', 'Saga (2012) Issue 001.cbz'), seen_reads)

        snapshot = library_import_progress.snapshot('scan-1')
        self.assertEqual(snapshot['state'], 'finished')
        steps = {s['key']: s for s in snapshot['steps']}
        self.assertTrue(all(s['status'] == 'done' for s in steps.values()))
        self.assertEqual(steps['find']['detail'], 'Found 4 comic files in 4 folders')
        self.assertEqual((steps['read']['done'], steps['read']['total']), (4, 4))
        self.assertEqual(steps['read']['detail'], '4 new files to review')
        self.assertEqual(
            steps['existing']['detail'],
            'None of the 2 series groups match a series you have'
        )
        self.assertEqual(steps['comicvine']['detail'], '2 titles searched')
        self.assertEqual(steps['preview']['detail'], '2 series groups ready to review')
        self.assertEqual(len(snapshot['notices']), 1)
        self.assertIn('in about 5 minutes', snapshot['notices'][0])

    def test_failed_scan_is_reported(self):
        with patch(
            'backend.features.library_import.RootFolders.get_folder_list',
            side_effect=RuntimeError('boom')
        ):
            with self.assertRaises(RuntimeError):
                propose_library_import(progress_id='scan-2')

        snapshot = library_import_progress.snapshot('scan-2')
        self.assertEqual(snapshot['state'], 'failed')
        self.assertEqual(snapshot['error'], 'RuntimeError')


class ImportReportsProgress(unittest.TestCase):
    def test_import_names_the_series_and_action(self):
        with TemporaryDirectory() as root:
            destination = join(root, 'Batman')
            source = join(root, 'inbox')
            makedirs(source)
            filepath = join(source, 'Batman Issue 001.cbz')
            with open(filepath, 'wb') as comic:
                comic.write(b'comic')

            volume = SimpleNamespace(vd=SimpleNamespace(
                folder=destination, title='Batman', year=1940
            ))
            seen = []

            def record(*_args, **_kwargs):
                seen.append(library_import_progress.snapshot('imp')['current'])

            def add(*_args, **_kwargs):
                record()
                raise VolumeAlreadyAdded(796, 11)

            with patch(
                'backend.features.library_import.RootFolders.get_all',
                return_value=[SimpleNamespace(folder=root, id=7)]
            ), patch(
                'backend.features.library_import.Library.add',
                side_effect=add
            ), patch(
                'backend.features.library_import.Library.get_volume',
                return_value=volume
            ), patch(
                'backend.features.library_import.scan_files',
                side_effect=record
            ), patch(
                'backend.features.library_import._match_unmatched_comicinfo_files'
            ), patch(
                'backend.features.library_import.mass_rename',
                side_effect=record
            ):
                import_library(
                    [{'id': 796, 'filepath': filepath,
                      'title': 'Batman (1940)'}],
                    rename_files=True,
                    progress_id='imp'
                )

        # The name the page sent is shown while the series is being added,
        # before Kapowarr has its own record of it.
        self.assertEqual(seen, [
            'Batman (1940): adding the series',
            'Batman (1940): linking files to issues',
            'Batman (1940): renaming files'
        ])
        snapshot = library_import_progress.snapshot('imp')
        self.assertEqual(snapshot['state'], 'finished')
        self.assertEqual(snapshot['mode'], 'import')
        step = snapshot['steps'][0]
        self.assertEqual((step['done'], step['total']), (1, 1))


if __name__ == '__main__':
    unittest.main()
