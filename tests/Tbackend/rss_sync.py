import unittest
from datetime import datetime, timedelta
from os import makedirs
from os.path import join
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import AsyncMock, Mock, patch

from flask import Flask

from backend.base.helpers import Singleton
from backend.features import search_discover
from backend.internals.db import (DBConnection, DBConnectionManager,
                                  close_db, set_db_location, setup_db)
from backend.internals.settings import Settings


class RSSSyncTest(unittest.TestCase):
    """RSS sync is the scheduled task that finds new downloads. It crashed
    because the setting that remembers the last sync didn't exist."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self._clear_singletons()
        self.app = Flask('rss-sync')
        self.app.teardown_appcontext(close_db)
        self.previous_db = DBConnection.default_file
        db_folder = join(self.tmp.name, 'db')
        makedirs(db_folder)
        set_db_location(db_folder)
        self.ctx = self.app.app_context()
        self.ctx.push()
        setup_db()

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

    def test_first_sync_looks_back_a_few_days_and_remembers_when_it_ran(self):
        indexer = Mock()
        indexer.get_indexer_data.return_value = {'enabled': True}
        indexer.discover = AsyncMock(return_value=[])
        indexer.shutdown = AsyncMock()

        with patch.object(
            search_discover.IndexerClients, 'get_all_clients',
            return_value=[indexer]
        ):
            self.assertEqual(search_discover.discover_downloads(), {})

        since = indexer.discover.call_args.args[0]
        self.assertGreater(since, datetime.now() - timedelta(days=4))
        self.assertLess(since, datetime.now() - timedelta(days=2))
        self.assertAlmostEqual(
            Settings().sv.last_rss_sync, round(time()), delta=5
        )


if __name__ == '__main__':
    unittest.main()
