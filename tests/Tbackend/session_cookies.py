import asyncio
import unittest
from unittest.mock import Mock, patch

import requests

from backend.base.helpers import AsyncSession, Session


class _NoFlareSolverr:
    def __init__(self, cookies=None):
        self.cookies = cookies or {}

    def get_ua_cookies(self, url):
        return 'test-agent', self.cookies

    def handle_cf_block(self, url, headers):
        return None


def _response(url):
    response = requests.Response()
    response.status_code = 200
    response.url = url
    response.request = Mock(method='GET', url=url)
    response._content = b''
    return response


class SessionCookies(unittest.TestCase):
    """requests 2.34 crashes when a cookie value is a dict, which broke every
    download link check when FlareSolverr wasn't set up."""

    def _session(self, cookies=None):
        with patch(
            'backend.implementations.flaresolverr.FlareSolverr',
            lambda: _NoFlareSolverr(cookies)
        ):
            return Session()

    def test_request_without_cf_cookie(self):
        session = self._session()
        url = 'https://example.com/file'
        with patch.object(
            requests.Session, 'request', return_value=_response(url)
        ):
            self.assertEqual(session.get(url).status_code, 200)
        self.assertEqual(len(session.cookies), 0)
        self.assertEqual(session.headers['User-Agent'], 'test-agent')

    def test_request_with_cf_cookies(self):
        session = self._session({'cf_clearance': 'abc', 'other': 'def'})
        url = 'https://example.com/file'
        with patch.object(
            requests.Session, 'request', return_value=_response(url)
        ):
            session.get(url)
        self.assertEqual(session.cookies.get('cf_clearance'), 'abc')
        self.assertEqual(session.cookies.get('other'), 'def')

    def test_async_session_cookies(self):
        async def run(cookies):
            with patch(
                'backend.implementations.flaresolverr.FlareSolverr',
                lambda: _NoFlareSolverr(cookies)
            ):
                session = AsyncSession()
            try:
                with patch(
                    'aiohttp.ClientSession._request',
                    side_effect=RuntimeError('stop')
                ):
                    with self.assertRaises(RuntimeError):
                        await session._request('GET', 'https://example.com/')
                return {c.key: c.value for c in session.cookie_jar}
            finally:
                await session.close()

        self.assertEqual(asyncio.run(run({})), {})
        self.assertEqual(
            asyncio.run(run({'cf_clearance': 'abc'})),
            {'cf_clearance': 'abc'}
        )


if __name__ == '__main__':
    unittest.main()
