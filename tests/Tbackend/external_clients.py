import unittest
from os import makedirs
from os.path import join
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from flask import Flask

from backend.base.custom_exceptions import InvalidKeyValue
from backend.base.definitions import DownloadType
from backend.base.helpers import Singleton
from backend.implementations.external_client_manager import ExternalClients
from backend.implementations.external_clients.torrent.qBittorrent import \
    qBittorrent
from backend.internals.db import (DBConnection, DBConnectionManager,
                                  close_db, set_db_location, setup_db)


class ExternalClientsTest(unittest.TestCase):
    """Torrent clients can be added and edited from Settings -> Clients."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self._clear_singletons()
        self.app = Flask('external-clients')
        self.app.teardown_appcontext(close_db)
        self.previous_db = DBConnection.default_file
        db_folder = join(self.tmp.name, 'db')
        makedirs(db_folder)
        set_db_location(db_folder)
        self.ctx = self.app.app_context()
        self.ctx.push()
        setup_db()
        self.test_patch = patch.object(qBittorrent, 'test', return_value=None)
        self.test_patch.start()
        self.login_patch = patch.object(
            qBittorrent, '_login', return_value=MagicMock()
        )
        self.login_patch.start()

    def tearDown(self):
        self.test_patch.stop()
        self.login_patch.stop()
        ExternalClients.instances.clear()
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

    def _add(self):
        return ExternalClients.add(
            download_type=DownloadType.TORRENT, client_type='qBittorrent',
            enabled=True, title='qBit', base_url='http://localhost:8080/',
            username=None, password=None, api_token=None
        )

    def test_add_and_edit_without_a_login(self):
        client = self._add()
        client.update_client({
            'title': 'Home', 'enabled': True,
            'base_url': 'http://localhost:8080', 'username': None,
            'password': None, 'api_token': None
        })
        data = ExternalClients.get_client(client.id).get_client_data()
        self.assertEqual(data['title'], 'Home')
        self.assertIsNone(data['username'])

    def test_edit_with_a_login(self):
        client = self._add()
        client.update_client({
            'title': 'Home', 'enabled': False,
            'base_url': 'http://localhost:8080', 'username': 'admin',
            'password': 'pw', 'api_token': None
        })
        data = ExternalClients.get_client(client.id).get_client_data()
        self.assertEqual(data['username'], 'admin')
        self.assertFalse(data['enabled'])

    def test_edit_rejects_a_missing_title(self):
        client = self._add()
        with self.assertRaises(InvalidKeyValue):
            client.update_client({
                'title': None, 'enabled': True,
                'base_url': 'http://localhost:8080', 'username': None,
                'password': None, 'api_token': None
            })


if __name__ == '__main__':
    unittest.main()
