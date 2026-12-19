import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from backend.base.custom_exceptions import EnqueuingDownloadFailure
from backend.base.definitions import (DownloadState,
                                      EnqueuingDownloadFailureReason,
                                      GCDownloadSource, IssueData,
                                      QueryKeys, SearchAction,
                                      SpecialVersion)
from backend.features import search_full
from backend.features.download_queue import DownloadHandler
from backend.implementations import getcomics
from backend.implementations.matching import check_search_result_match
from backend.implementations.query_builders.DDL import (DDLQueryBuilder,
                                                        clean_query_title)


def _issue(id, number, date='2012-03-14', monitored=False):
    return IssueData(
        id=id, volume_id=1, comicvine_id=id, issue_number=str(number),
        calculated_issue_number=float(number), title=None, date=date,
        description='', monitored=monitored, files=[]
    )


def _result(**kwargs):
    result = {
        'series': 'Saga', 'year': None, 'volume_number': None,
        'special_version': None, 'issue_number': None, 'annual': False,
        'link': 'https://getcomics.org/other-comics/saga-5',
        'display_title': '', 'size': 1, 'indexer_id': 1,
        'indexer_title': 'GetComics'
    }
    result.update(kwargs)
    return result


class QueryBuilding(unittest.TestCase):
    def test_punctuation_that_sites_write_differently_is_dropped(self):
        self.assertEqual(clean_query_title('Batman: Year One'), 'Batman Year One')
        self.assertEqual(clean_query_title('Y: The Last Man'), 'Y The Last Man')
        self.assertEqual(clean_query_title("Harley Quinn's Hits"), 'Harley Quinn Hits')
        self.assertEqual(clean_query_title('Superman & Lois'), 'Superman Lois')
        self.assertEqual(clean_query_title('Batman - Black and White'), 'Batman Black and White')
        self.assertEqual(clean_query_title('Spider-Man'), 'Spider-Man')

    def _keys(self, issue_year):
        return QueryKeys(
            titles=['Saga'], year=2012, volume_number=1,
            special_version=SpecialVersion.NORMAL, issue_number='61',
            issue_year=issue_year
        )

    def test_issue_queries_use_the_issue_year(self):
        builder = DDLQueryBuilder()
        query = builder.next_query(SearchAction.SEARCH_ISSUE, self._keys(2023))
        self.assertEqual(query['query'], 'Saga #61 (2023)')

    def test_issue_queries_fall_back_to_the_volume_year(self):
        builder = DDLQueryBuilder()
        query = builder.next_query(SearchAction.SEARCH_ISSUE, self._keys(None))
        self.assertEqual(query['query'], 'Saga #61 (2012)')

    def test_unknown_years_are_left_out(self):
        builder = DDLQueryBuilder()
        keys = self._keys(None)
        keys.year = None
        query = builder.next_query(SearchAction.SEARCH_ISSUE, keys)
        self.assertEqual(query['query'], 'Saga #61')

    def test_planner_passes_the_issue_year(self):
        from backend.implementations.search_action_planner import \
            SearchActionPlanner
        volume = SimpleNamespace(
            title='Saga', alt_title=None, year=2012, volume_number=1,
            special_version=SpecialVersion.NORMAL
        )
        planner = SearchActionPlanner(
            volume, [_issue(61, 61, '2023-01-04')], [61]  # type: ignore
        )
        action, keys = planner.next_action()
        self.assertEqual(action, SearchAction.SEARCH_ISSUE)
        self.assertEqual(keys.issue_year, 2023)


class PackMatching(unittest.TestCase):
    def setUp(self):
        self.volume = SimpleNamespace(
            title='Saga', alt_title=None, year=2012, volume_number=1,
            special_version=SpecialVersion.NORMAL
        )
        self.issues = [_issue(i, i) for i in range(1, 13)]
        self.years = {float(i): 2012 for i in range(1, 13)}
        patcher = patch(
            'backend.implementations.matching.blocklist_contains',
            return_value=False
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_issue_search_accepts_a_pack_with_the_issue(self):
        match = check_search_result_match(
            _result(issue_number=(1.0, 12.0)),  # type: ignore
            self.volume, self.issues, self.years, 5.0  # type: ignore
        )
        self.assertTrue(match['match'])

    def test_issue_search_rejects_a_pack_without_the_issue(self):
        match = check_search_result_match(
            _result(issue_number=(7.0, 12.0)),  # type: ignore
            self.volume, self.issues, self.years, 5.0  # type: ignore
        )
        self.assertFalse(match['match'])

    def _vai_match(self, title, issue=None):
        from backend.base.file_extraction import extract_filename_data
        from backend.implementations.matching import match_search_result
        volume = SimpleNamespace(
            title='Something is Killing the Children', alt_title=None,
            year=2020, volume_number=1,
            special_version=SpecialVersion.VOLUME_AS_ISSUE
        )
        issues = [_issue(i, i, date=f'{2019 + i}-01-01') for i in range(1, 10)]
        years = {float(i): 2019 + i for i in range(1, 10)}
        result = {
            **extract_filename_data(
                title, assume_volume_number=False, fix_year=True
            ),
            'link': 'https://getcomics.org/x', 'display_title': title,
            'size': 1, 'indexer_id': 1, 'indexer_title': 'GetComics'
        }
        return match_search_result(
            result, volume, issues, years, issue  # type: ignore
        )[1]

    def test_volume_as_issue_series_rejects_single_issues(self):
        for title in (
            'Something is Killing the Children #9 (2028)',
            'Something is Killing the Children #1 - 9 (2028)',
        ):
            for issue in (None, 9.0):
                match = self._vai_match(title, issue)
                self.assertFalse(match['match'], (title, issue))

        self.assertEqual(
            self._vai_match('Something is Killing the Children #9 (2028)')[
                'match_issue'
            ],
            'Single issues, but this series is collected volumes'
        )

    def test_volume_as_issue_series_accepts_volumes(self):
        for title in (
            'Something is Killing the Children Vol. 9 (TPB) (2028)',
            'Something is Killing the Children Vol. 9 (2028)',
        ):
            for issue in (None, 9.0):
                match = self._vai_match(title, issue)
                self.assertTrue(match['match'], (title, issue, match))

    def test_volume_as_issue_page_skips_single_issue_groups(self):
        from backend.base.file_extraction import extract_filename_data
        from backend.implementations.matching import download_group_filter
        volume = SimpleNamespace(
            title='Something is Killing the Children', alt_title=None,
            year=2020, volume_number=1,
            special_version=SpecialVersion.VOLUME_AS_ISSUE
        )
        issues = [_issue(i, i) for i in range(1, 10)]

        def keeps(title):
            return download_group_filter(
                extract_filename_data(
                    title, assume_volume_number=False, fix_year=True
                ),
                volume, 2028, issues  # type: ignore
            )

        self.assertFalse(keeps('Something is Killing the Children #9 (2028)'))
        self.assertTrue(keeps('Something is Killing the Children Vol. 9 (2028)'))

    def test_exact_issue_ranks_above_pack(self):
        coordinator = search_full.SearchCoordinator.__new__(
            search_full.SearchCoordinator
        )
        coordinator.volume_data = self.volume
        exact = {**_result(issue_number=5.0), 'match': True}
        pack = {**_result(issue_number=(1.0, 12.0)), 'match': True}
        ranked = sorted(
            [pack, exact],
            key=lambda r: coordinator._rank_search_result(r, 2012, 5.0)  # type: ignore
        )
        self.assertIs(ranked[0], exact)


class AutoSearchMonitoring(unittest.TestCase):
    def _run(self, respect_monitoring, issue_id=None, results=()):
        volume = Mock()
        volume.get_data.return_value = SimpleNamespace(
            monitored=False, special_version=SpecialVersion.NORMAL
        )
        volume.get_issues.return_value = [_issue(1, 1), _issue(2, 2)]
        volume.get_open_issues.return_value = [(1, 1.0), (2, 2.0)]
        issue = Mock()
        issue.get_data.return_value = _issue(1, 1)
        issue.get_files.return_value = []
        volume.get_issue.return_value = issue

        coordinator = Mock()
        coordinator.search = AsyncMock(return_value=list(results))
        with patch.object(search_full, 'Volume', return_value=volume), \
                patch.object(
                    search_full, 'SearchCoordinator', return_value=coordinator
                ) as coordinator_class:
            found = search_full.auto_search(
                1, issue_id, respect_monitoring=respect_monitoring
            )
        return found, coordinator_class, volume

    def test_scheduled_search_skips_unmonitored_volumes(self):
        found, coordinator_class, _ = self._run(True)
        self.assertEqual(found, [])
        coordinator_class.assert_not_called()

    def test_user_search_includes_unmonitored_volumes(self):
        _, coordinator_class, volume = self._run(False)
        volume.get_open_issues.assert_called_once_with(monitored_only=False)
        coordinator_class.assert_called_once_with(1, [1, 2])

    def test_user_issue_search_includes_unmonitored_issues(self):
        _, coordinator_class, _ = self._run(False, issue_id=1)
        coordinator_class.assert_called_once_with(1, [1])

    def test_issue_search_skips_packs_that_redownload_owned_issues(self):
        pack = {**_result(issue_number=(1.0, 2.0)), 'match': True}
        volume_open = [(1, 1.0)]  # issue 2 already has a file

        volume = Mock()
        volume.get_data.return_value = SimpleNamespace(
            monitored=True, special_version=SpecialVersion.NORMAL
        )
        volume.get_issues.return_value = [_issue(1, 1), _issue(2, 2)]
        volume.get_open_issues.return_value = volume_open
        issue = Mock()
        issue.get_data.return_value = _issue(1, 1, monitored=True)
        issue.get_files.return_value = []
        volume.get_issue.return_value = issue
        coordinator = Mock()
        coordinator.search = AsyncMock(return_value=[pack])
        with patch.object(search_full, 'Volume', return_value=volume), \
                patch.object(
                    search_full, 'SearchCoordinator', return_value=coordinator
                ):
            self.assertEqual(search_full.auto_search(1, 1), [])


class ManualSearchMissingIssues(unittest.TestCase):
    def _run(self, open_issues):
        volume = Mock()
        volume.get_data.return_value = SimpleNamespace(title='Saga', year=2012)
        volume.get_open_issues.return_value = open_issues
        volume.get_issues.return_value = [_issue(1, 1), _issue(2, 2)]
        coordinator = Mock()
        coordinator.search = AsyncMock(return_value=[])
        coordinator.unreachable_indexers = []
        with patch.object(search_full, 'Volume', return_value=volume), \
                patch.object(
                    search_full, 'SearchCoordinator', return_value=coordinator
                ) as coordinator_class:
            search_full.manual_search(1)
        return coordinator_class

    def test_volume_search_only_looks_for_missing_issues(self):
        self._run([(2, 2.0)]).assert_called_once_with(1, [2])

    def test_complete_volume_searches_every_issue(self):
        self._run([]).assert_called_once_with(1, [1, 2])


class MirrorRetry(unittest.TestCase):
    def test_retry_group_skips_failed_links(self):
        group = {
            'web_sub_title': 'Saga #5',
            'info': {'special_version': None, 'issue_number': 5.0},
            'links': {
                GCDownloadSource.MEGA: ['https://mega.nz/file/a'],
                GCDownloadSource.PIXELDRAIN: ['https://pixeldrain.com/u/b'],
            }
        }
        made = []

        class FakeDownload:
            def __init__(self, download_link, **kwargs):
                made.append(download_link)

        async def purify(source, link):
            return link, FakeDownload

        with patch.object(getcomics, 'Volume'), \
                patch.object(getcomics, 'refine_special_version',
                             side_effect=lambda v, info: info), \
                patch.object(getcomics, 'iter_commit', iter), \
                patch.dict(getcomics.__dict__, {'__purify_link': purify}):
            result = asyncio.run(getcomics._retry_download_group(
                [group], 'Saga #5', 'https://getcomics.org/x', 'Saga',
                1, None, False, {'https://mega.nz/file/a'}
            ))

        self.assertIsInstance(result, FakeDownload)
        self.assertEqual(made, ['https://pixeldrain.com/u/b'])

    def test_unexpected_mirror_error_moves_on_to_next_mirror(self):
        group = {
            'web_sub_title': 'Saga #5',
            'info': {'special_version': None, 'issue_number': 5.0},
            'links': {
                GCDownloadSource.MEGA: ['https://mega.nz/file/a'],
                GCDownloadSource.PIXELDRAIN: ['https://pixeldrain.com/u/b'],
                GCDownloadSource.MEDIAFIRE: ['https://mediafire.com/c'],
            }
        }

        class BrokenDownload:
            def __init__(self, download_link, **kwargs):
                raise AttributeError("'dict' object has no attribute")

        class FakeDownload:
            def __init__(self, download_link, **kwargs):
                self.link = download_link

        async def purify(source, link):
            if source == GCDownloadSource.PIXELDRAIN:
                raise asyncio.TimeoutError
            if source == GCDownloadSource.MEGA:
                return link, BrokenDownload
            return link, FakeDownload

        with patch.object(getcomics, 'Volume'), \
                patch.object(getcomics, 'refine_special_version',
                             side_effect=lambda v, info: info), \
                patch.object(getcomics, 'iter_commit', iter), \
                patch.object(getcomics.LOGGER, 'exception'), \
                patch.dict(getcomics.__dict__, {'__purify_link': purify}):
            result = asyncio.run(getcomics._retry_download_group(
                [group], 'Saga #5', 'https://getcomics.org/x', 'Saga',
                1, None, False, set()
            ))

        self.assertEqual(result.link, 'https://mediafire.com/c')

    def test_retry_group_reports_when_nothing_else_works(self):
        group = {
            'web_sub_title': 'Saga #5',
            'info': {'special_version': None, 'issue_number': 5.0},
            'links': {GCDownloadSource.MEGA: ['https://mega.nz/file/a']}
        }
        with patch.object(getcomics, 'Volume'), \
                patch.object(getcomics, 'iter_commit', iter), \
                patch.object(getcomics, 'refine_special_version',
                             side_effect=lambda v, info: info):
            with self.assertRaises(EnqueuingDownloadFailure) as ctx:
                asyncio.run(getcomics._retry_download_group(
                    [group], 'Saga #5', 'https://getcomics.org/x', 'Saga',
                    1, None, False, {'https://mega.nz/file/a'}
                ))
        self.assertEqual(
            ctx.exception.reason,
            EnqueuingDownloadFailureReason.NO_WORKING_LINKS
        )

    def _failed_download(self, **kwargs):
        values = dict(
            web_link='https://getcomics.org/x', web_sub_title='Saga #5',
            download_link='https://mega.nz/file/a',
            pure_link='https://mega.nz/file/a', volume_id=1, issue_id=None,
            state=DownloadState.FAILED_STATE
        )
        values.update(kwargs)
        return SimpleNamespace(**values)

    def _handler(self):
        handler = object.__new__(DownloadHandler)
        handler.settings = SimpleNamespace(
            sv=SimpleNamespace(downloads_enabled=True)
        )
        handler._failed_links = {}
        return handler

    def test_failed_download_is_queued_again_from_another_link(self):
        handler = self._handler()
        new_download = SimpleNamespace(source_name='Pixeldrain')
        page = Mock()
        page.load_data = AsyncMock()
        page.create_retry_download = AsyncMock(return_value=new_download)
        with patch('backend.features.download_queue.GetComicsPage',
                   return_value=page), \
                patch.object(
                    DownloadHandler,
                    '_DownloadHandler__prepare_downloads_for_queue',
                    side_effect=lambda d, forced_match: d
                ) as prepare, \
                patch.object(DownloadHandler, 'queue', []):
            self.assertTrue(handler._retry_from_other_link(
                self._failed_download(), True  # type: ignore
            ))
            self.assertEqual(DownloadHandler.queue, [new_download])
        prepare.assert_called_once_with([new_download], forced_match=True)
        skip = page.create_retry_download.call_args.args[4]
        self.assertIn('https://mega.nz/file/a', skip)

    def test_no_retry_without_a_page(self):
        handler = self._handler()
        self.assertFalse(handler._retry_from_other_link(
            self._failed_download(web_link=None), False  # type: ignore
        ))

    def test_retry_gives_up_when_no_other_link_works(self):
        handler = self._handler()
        page = Mock()
        page.load_data = AsyncMock()
        page.create_retry_download = AsyncMock(
            side_effect=EnqueuingDownloadFailure(
                EnqueuingDownloadFailureReason.NO_WORKING_LINKS
            )
        )
        with patch('backend.features.download_queue.GetComicsPage',
                   return_value=page):
            self.assertFalse(handler._retry_from_other_link(
                self._failed_download(), False  # type: ignore
            ))


class UnreachableSite(unittest.TestCase):
    def _coordinator(self, failed):
        from backend.base.definitions import QueryResult

        class Indexer:
            def __init__(self):
                self.searches = 0
                self.stopped = False
            def get_indexer_data(self):
                return {'title': 'GetComics'}
            async def search(self, query):
                self.searches += 1
                return QueryResult([], next_page_available=False, failed=failed)
            async def shutdown(self):
                self.stopped = True

        planner = Mock()
        planner.next_action.return_value = (SearchAction.SEARCH_VOLUME, {})
        builder = Mock()
        builder.next_query.return_value = {
            'query': 'Saga', 'page': 1, 'total_available_variations': 1
        }
        indexer = Indexer()
        coordinator = search_full.SearchCoordinator.__new__(
            search_full.SearchCoordinator
        )
        coordinator.volume_data = SimpleNamespace(
            title='Saga', volume_number=1, year=2012
        )
        coordinator.issue_data = []
        coordinator.number_to_year = {}
        coordinator.wanted_issues = [1]
        coordinator.found_results = []
        coordinator.found_links = set()
        coordinator.unreachable_indexers = []
        coordinator.is_issue_search = False
        coordinator.indexers = [{
            'indexer': indexer, 'query_builder': builder,
            'search_action_planner': planner
        }]
        return coordinator, indexer, planner

    def test_unreachable_site_stops_after_one_request(self):
        coordinator, indexer, planner = self._coordinator(failed=True)
        self.assertEqual(asyncio.run(coordinator.search()), [])
        self.assertEqual(indexer.searches, 1)
        self.assertTrue(indexer.stopped)
        self.assertEqual(coordinator.unreachable_indexers, ['GetComics'])
        planner.process_stats.assert_not_called()

    def test_manual_search_reports_an_unreachable_site(self):
        from backend.base.custom_exceptions import SearchSourceUnreachable
        coordinator = Mock()
        coordinator.search = AsyncMock(return_value=[])
        coordinator.unreachable_indexers = ['GetComics']
        volume = Mock()
        volume.get_data.return_value = SimpleNamespace(title='Saga', year=2012)
        volume.get_open_issues.return_value = [(1, 1.0)]
        with patch.object(search_full, 'Volume', return_value=volume), \
                patch.object(search_full, 'SearchCoordinator',
                             return_value=coordinator):
            with self.assertRaises(SearchSourceUnreachable) as ctx:
                search_full.manual_search(1)
        self.assertEqual(ctx.exception.api_response['code'], 503)
        self.assertIn(
            'GetComics',
            ctx.exception.api_response['result']['description']
        )


if __name__ == '__main__':
    unittest.main()
