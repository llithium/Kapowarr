import asyncio
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

from backend.base.custom_exceptions import (CVRateLimitReached,
                                            CVUnreachable, VolumeNotMatched)
from backend.base.helpers import normalise_year
from backend.implementations.comicvine import (ComicVine, _volume_search_cache,
                                               _VolumeSearchCache)
from backend.implementations.volume_search import (VolumeQuery,
                                                   extract_cv_volume_id,
                                                   is_foreign_edition,
                                                   is_foreign_publisher,
                                                   parse_volume_query,
                                                   rank_volumes, score_title,
                                                   separate_joined_words)


def raw_volume(
    cv_id, name, year=2000, issues=10, publisher='DC Comics',
    aliases='', description='', deck=''
):
    return {
        'id': cv_id,
        'name': name,
        'start_year': str(year),
        'deck': deck,
        'description': description,
        'image': {'small_url': f'https://example.test/{cv_id}.jpg'},
        'site_detail_url': f'https://example.test/{cv_id}',
        'aliases': aliases,
        'publisher': {'name': publisher} if publisher else None,
        'count_of_issues': issues
    }


class ParseQuery(unittest.TestCase):
    def test_details_are_taken_out_of_the_title(self):
        for query, expected in {
            'Batman': VolumeQuery('Batman'),
            'Batman (2016)': VolumeQuery('Batman', year=2016),
            'batman 2016': VolumeQuery(
                'batman', year=2016, full_title='batman 2016'
            ),
            'Batman vol 3': VolumeQuery('Batman', volume_number=3),
            'Batman v2 (2011)': VolumeQuery(
                'Batman', year=2011, volume_number=2
            ),
            'Gen13 #5': VolumeQuery('Gen13', issue_number=5),
            'Batman_012_(2016)_(digital).cbz': VolumeQuery(
                'Batman', year=2016, issue_number=12
            ),
        }.items():
            with self.subTest(query):
                self.assertEqual(parse_volume_query(query), expected)

    def test_numbers_of_the_title_are_kept(self):
        for query in (
            '52', '1984', '100 Bullets', '2000 AD', 'Spider-Man 2099',
            'Gen 13', 'Weapon X 2', 'V for Vendetta', 'vol 2'
        ):
            with self.subTest(query):
                self.assertEqual(parse_volume_query(query), VolumeQuery(query))

    def test_ids_and_links(self):
        for query, expected in {
            '4050-796': '4050-796',
            'cv:796': 'cv:796',
            ' CV: 796': 'cv:796',
            'https://comicvine.gamespot.com/batman/4050-796/': '4050-796',
            'Batman': None,
            '796': None
        }.items():
            with self.subTest(query):
                self.assertEqual(extract_cv_volume_id(query), expected)

    def test_separate_joined_words(self):
        self.assertEqual(separate_joined_words('Gen13'), 'Gen 13')
        self.assertEqual(separate_joined_words('Gen 13'), 'Gen 13')


class ScoreTitle(unittest.TestCase):
    def test_same_title_written_differently(self):
        for query, title in (
            ('batman year one', 'Batman: Year One'),
            ('spiderman', 'Spider-Man'),
            ('x men', 'X-Men'),
            ('gen 13', 'Gen13'),
            ('sandman', 'The Sandman'),
            ('aphrodite 9', 'Aphrodite IX'),
            ('y last man', 'Y: The Last Man')
        ):
            with self.subTest(query):
                self.assertGreaterEqual(score_title(query, title), 98)

    def test_publisher_in_query(self):
        self.assertGreaterEqual(
            score_title('image invincible', 'Invincible', 'Image'), 94
        )

    def test_typos_are_close(self):
        for query, title in (
            ('walking ded', 'The Walking Dead'),
            ('genn13', 'Gen13'),
            ('invinceble', 'Invincible'),
            ('batmn', 'Batman'),
            ('teenage ninja turtles', 'Teenage Mutant Ninja Turtles')
        ):
            with self.subTest(query):
                self.assertGreaterEqual(score_title(query, title), 60)
                self.assertLess(score_title(query, title), 94)

    def test_other_titles_are_not_close(self):
        for query, title in (
            ('batman', 'Batgirl'),
            ('the walking dead', 'The Dead'),
            ('saga', 'Sage')
        ):
            with self.subTest(query):
                self.assertLess(score_title(query, title), 94)
        self.assertEqual(score_title('batman', 'The Flash'), 0)


class FindVolumes(unittest.TestCase):
    def setUp(self):
        _volume_search_cache.clear()
        self.addCleanup(_volume_search_cache.clear)

        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE volumes (comicvine_id INTEGER, id INTEGER)')
        db.execute('INSERT INTO volumes VALUES (2, 20)')
        for target, kwargs in (
            ('get_db', {'side_effect': db.cursor}),
            ('AsyncSession', {})
        ):
            patcher = patch(
                f'backend.implementations.comicvine.{target}', **kwargs
            )
            patcher.start()
            self.addCleanup(patcher.stop)

        self.comicvine = ComicVine.__new__(ComicVine)
        self.calls = []

    def find(self, query, answer):
        async def call_api(session, path, params, default=None):
            self.calls.append((path, params))
            result = answer(path, params)
            if isinstance(result, Exception):
                raise result
            return {'results': result}

        with patch.object(
            self.comicvine, '_ComicVine__call_api', side_effect=call_api
        ):
            return asyncio.run(self.comicvine.find_volumes(query))

    def test_most_likely_volume_comes_first(self):
        volumes = [
            raw_volume(1, 'Batman: Year One', 1988, 1),
            raw_volume(
                5, 'Batman', 2017, 90, 'Panini',
                description='<p>German translation of Batman.</p>'
            ),
            raw_volume(2, 'Batman', 2011, 52),
            raw_volume(3, 'Batman', 2016, 160),
            raw_volume(6, 'The Flash', 2016, 90),
            raw_volume(4, 'Batman', 1940, 716)
        ]
        results = self.find('batman', lambda *_: volumes)
        self.assertEqual(
            [r['comicvine_id'] for r in results], [4, 3, 2, 1, 5, 6]
        )
        self.assertEqual(
            [r['match'] for r in results],
            ['exact', 'exact', 'exact', 'close', 'foreign', 'loose']
        )
        self.assertEqual(
            {r['comicvine_id'] for r in results if r['already_added']}, {2}
        )

        for query, expected in (
            ('batman 2016', 3), ('Batman (2011)', 2), ('batman 1995', 4)
        ):
            with self.subTest(query):
                results = self.find(query, lambda *_: volumes)
                self.assertEqual(results[0]['comicvine_id'], expected)

    def test_a_good_search_takes_one_request_and_repeating_it_none(self):
        volumes = [raw_volume(1, 'Saga', 2012, 72, 'Image')]
        first = self.find('Saga', lambda *_: volumes)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][1]['query'], 'saga')
        self.assertEqual(self.find(' saga (2012)', lambda *_: volumes), first)
        self.assertEqual(self.find('cv:1', lambda *_: volumes), first)
        self.assertEqual(len(self.calls), 1)

    def test_joined_numbers_are_searched_both_ways(self):
        results = self.find('gen13', lambda path, params: {
            'gen13': [raw_volume(1, 'Gen13', 1995, 77)],
            'gen 13': [
                raw_volume(1, 'Gen13', 1995, 77),
                raw_volume(3, 'Gen 13', 2006, 39)
            ]
        }[params['query']])
        self.assertEqual([r['comicvine_id'] for r in results], [1, 3])
        self.assertEqual({r['match'] for r in results}, {'exact'})

    def test_year_that_belongs_to_the_title(self):
        results = self.find('wonder woman 1984', lambda path, params: {
            'wonder woman': [raw_volume(1, 'Wonder Woman', 1942, 329)],
            'wonder woman 1984': [raw_volume(3, 'Wonder Woman 1984', 2020, 1)]
        }[params['query']])
        self.assertEqual(results[0]['comicvine_id'], 3)

    def test_typo_falls_back_to_similar_names(self):
        def answer(path, params):
            if path == '/search':
                return []
            self.assertEqual(params['filter'], 'name:invin')
            return [
                raw_volume(3, 'Invincible Iron Man', 2008, 33, 'Marvel'),
                raw_volume(1, 'Invincible', 2003, 144, 'Image')
            ]

        results = self.find('invinceble', answer)
        self.assertEqual(results[0]['comicvine_id'], 1)
        self.assertEqual([c[0] for c in self.calls], ['/search', '/volumes'])

    def test_typo_in_the_start_of_the_word(self):
        results = self.find('wachmen', lambda path, params: {
            'name:wach': [raw_volume(3, 'Wachen! Wachen!', 2002, 1)],
            'name:hmen': [raw_volume(1, 'Watchmen', 1986, 12)]
        }.get(params.get('filter'), []))
        self.assertEqual(results[0]['comicvine_id'], 1)
        self.assertEqual(len(self.calls), 3)

    def test_typo_in_one_of_the_words(self):
        # The other word gives enough close results, but not the main volume
        results = self.find('amazng spiderman', lambda path, params: (
            [raw_volume(1, 'The Amazing Spider-Man', 1963, 651)]
            if params.get('filter') == 'name:amaz' else
            [raw_volume(3, 'Spider-Man', 1990, 100)] * 100
        ))
        self.assertEqual(results[0]['comicvine_id'], 1)
        self.assertEqual(len(self.calls), 2)

    def test_abbreviation_is_searched_in_full(self):
        results = self.find('TMNT', lambda path, params: {
            'tmnt': [raw_volume(3, 'TMNT: Journeys', 2025, 16, 'IDW')],
            'teenage mutant ninja turtles': [
                raw_volume(1, 'Teenage Mutant Ninja Turtles', 1984, 62)
            ]
        }[params['query']])
        self.assertEqual([r['comicvine_id'] for r in results], [1, 3])

    def test_second_page_if_foreign_editions_fill_the_first(self):
        foreign = [
            raw_volume(i, 'Hellboy', 2000, 5, 'Norma Editorial')
            for i in range(100, 200)
        ]
        original = raw_volume(
            1, 'Hellboy: Seed of Destruction', 1994, 4, 'Dark Horse Comics'
        )
        results = self.find('hellboy', lambda path, params: (
            foreign if params['page'] == 1 else [original]
        ))
        self.assertEqual(results[0]['comicvine_id'], 1)
        self.assertEqual({r['match'] for r in results[1:]}, {'foreign'})
        self.assertEqual(len(self.calls), 2)

    def test_series_made_of_subtitled_volumes(self):
        parts = [
            raw_volume(2, 'Sin City: A Dame to Kill For', 1993, 6),
            raw_volume(3, 'Sin City: Hell and Back', 1999, 9),
            raw_volume(1, 'Sin City: The Hard Goodbye', 1991, 13),
            raw_volume(4, 'Sin City: Silent Night', 1995, 1),
            raw_volume(5, 'Sin City', 1973, 1, 'Cozmic Comics'),
            raw_volume(6, 'Sin City Angels', 1980, 2, 'Eros Comix')
        ]
        results = self.find('sin city', lambda *_: parts)
        self.assertEqual(
            [r['comicvine_id'] for r in results][:4], [1, 2, 3, 5]
        )
        self.assertEqual(
            [r['match'] for r in results], ['exact'] * 4 + ['close'] * 2
        )

        # The volume with just the name is what is meant if it is a real one
        _volume_search_cache.clear()
        results = self.find('sin city', lambda *_: [
            *parts, raw_volume(7, 'Sin City', 2000, 20)
        ])
        self.assertEqual(results[0]['comicvine_id'], 7)

    def test_no_needless_requests_after_a_good_match(self):
        results = self.find('genn13', lambda path, params: {
            'genn 13': [raw_volume(1, 'Gen 13', 1995, 80)]
        }.get(params.get('query'), []))
        self.assertEqual(results[0]['comicvine_id'], 1)
        self.assertEqual(len(self.calls), 2)

        self.calls.clear()
        self.find('lady deth', lambda *_: [raw_volume(1, 'Lady Death')])
        self.assertEqual(len(self.calls), 1)

    def test_words_that_belong_together(self):
        results = self.find('dare devil', lambda path, params: {
            'dare devil': [raw_volume(3, 'Danger Devil', 2020, 3)],
            'daredevil': [raw_volume(1, 'Daredevil', 1964, 381)]
        }[params['query']])
        self.assertEqual(results[0]['comicvine_id'], 1)

    def test_words_in_the_same_order_go_first(self):
        self.assertGreater(
            score_title('lock and key', 'Locke & Key: Clockworks'),
            score_title('lock and key', 'Key Ring Lock')
        )

    def test_foreign_publishers(self):
        for publisher in (
            'Panini Verlag', 'ECC Ediciones', 'Éditions Glénat', 'Semic S.A.',
            'TM-Semic', 'Grupo Editorial Vid', 'G. Floy Studio'
        ):
            self.assertTrue(is_foreign_publisher(publisher), publisher)
        for publisher in (
            '', 'DC Comics', 'Marvel', 'Marvel UK/Panini UK', 'Image',
            'Europe Comics', 'Dark Horse Comics', 'Titan Comics'
        ):
            self.assertFalse(is_foreign_publisher(publisher), publisher)

    def test_foreign_descriptions(self):
        for description in (
            '<p>Mexican publication.</p>',
            '<p><em>German translation of </em><a href="#">Batman</a>. More.</p>',
            '<p>Published by the Brazilian wing of Panini Comics.</p>',
            '<p>Series of French collections.</p>',
            'Dutch (Netherlands) publication.',
            'Batman comics from Italy.',
            'swedish publication',
            'Spanish translations of various Batman comics.',
            'Argentinian Spanish language translation',
            'Published in Danmark',
            'French series.',
            'German monthly title.',
            'French translation of the English digital series',
            'Proper Korean Title : X'
        ):
            self.assertTrue(is_foreign_edition('X', description), description)
        for description in (
            None, '', '.', 'Series of hardcover collections.',
            'Facsimile Edition of Batman #1.',
            'Published by the UK wing of Panini Comics.',
            'Series of digital reprints.', 'British publication.',
            'English translation of the French edition.',
            'For the German translation, see Witchblade.',
            'Japanese series about a boy who finds a sword.',
            'A story about a German soldier. The first edition sold out.'
        ):
            self.assertFalse(is_foreign_edition('X', description), description)

    def test_range_of_start_years(self):
        self.assertEqual(normalise_year('2003-2006'), 2003)
        self.assertEqual(normalise_year('199-'), 1990)

    def test_rate_limit_is_reported_unless_there_are_results(self):
        for error in (CVRateLimitReached(), CVUnreachable()):
            with self.assertRaises(type(error)):
                self.find('batman', lambda *_: error)
        self.assertEqual(CVUnreachable().api_response['code'], 503)

        results = self.find('gen13', lambda path, params: (
            [raw_volume(1, 'Gen13')] if params['query'] == 'gen13'
            else CVRateLimitReached()
        ))
        self.assertEqual(len(results), 1)

        # Results that don't fit aren't better than telling what is wrong
        with self.assertRaises(CVRateLimitReached):
            self.find('invinceble gen', lambda path, params: (
                [raw_volume(3, 'The Flash')] if path == '/search'
                else CVRateLimitReached()
            ))

    def test_unknown_id_gives_no_results(self):
        self.assertEqual(
            self.find('cv:99', lambda *_: VolumeNotMatched()), []
        )
        self.assertEqual(self.find('cv:abc', lambda *_: []), [])

    def test_volume_without_image_or_publisher(self):
        volume = {**raw_volume(1, 'Saga', publisher=None), 'image': None}
        results = self.find('saga', lambda *_: [volume])
        self.assertEqual(results[0]['cover_link'], '')

    def test_adding_a_found_volume_skips_its_request(self):
        self.find('saga', lambda *_: [raw_volume(1, 'Saga', 2012, 72)])
        self.comicvine.fetch_issues = AsyncMock(return_value=[{'id': 1}])
        with patch(
            'backend.implementations.comicvine.AsyncSession'
        ) as session, patch.object(
            self.comicvine, '_ComicVine__call_api'
        ) as call_api:
            session.return_value.__aenter__.return_value.get_content = \
                AsyncMock(return_value=b'cover')
            volume = asyncio.run(self.comicvine.fetch_volume(1))
            self.assertEqual(volume['title'], 'Saga')
            self.assertEqual(volume['issues'], [{'id': 1}])
            call_api.assert_not_called()

            # Don't add a volume without its issues at the rate limit
            self.comicvine.fetch_issues = AsyncMock(return_value=[])
            with self.assertRaises(CVRateLimitReached):
                asyncio.run(self.comicvine.fetch_volume(1))


class SearchCache(unittest.TestCase):
    def test_entries_expire_and_are_limited(self):
        cache = _VolumeSearchCache(max_age=60, max_searches=2)
        for name in ('a', 'b', 'c'):
            cache.store(name, [{'comicvine_id': ord(name)}])
        self.assertIsNone(cache.get('a'))
        self.assertEqual(cache.get_volume(ord('c')), {'comicvine_id': 99})
        cache.max_age = -1
        self.assertIsNone(cache.get('c'))
        self.assertIsNone(cache.get_volume(ord('c')))


if __name__ == '__main__':
    unittest.main()
