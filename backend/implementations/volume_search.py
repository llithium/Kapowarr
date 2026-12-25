# -*- coding: utf-8 -*-

"""
Understand what is typed into the volume search and rank ComicVine's results

ComicVine matches any of the words in a query and orders the results its own
way, so the series that is meant can end up below reprints, foreign editions and
titles that only share a word with it. The functions here work out which title,
year, volume and issue are asked for, and sort the results accordingly. They
don't make any requests.
"""

from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from math import log10
from re import IGNORECASE, compile
from typing import Any, Dict, List, Tuple, Union

from backend.base.definitions import VolumeMatch, VolumeMetadata
from backend.base.helpers import fully_normalise_string

EXACT_TITLE_SCORE = 94
"From this title score on, a result has the title that was searched for"

GOOD_TITLE_SCORE = 80
"From this title score on, only a typo or a missing word is in between"

CLOSE_TITLE_SCORE = 60
"From this title score on, the title contains or resembles what was searched for"

_articles = {'the', 'a', 'an', 'and'}
_match_order = {
    VolumeMatch.EXACT: 0,
    VolumeMatch.CLOSE: 1,
    VolumeMatch.FOREIGN: 2,
    VolumeMatch.LOOSE: 3
}

# Used a lot, but unknown to ComicVine: these volumes don't have it as an alias
_abbreviations = {
    'asm': 'amazing spider-man',
    'gotg': 'guardians of the galaxy',
    'mmpr': 'mighty morphin power rangers',
    'tmnt': 'teenage mutant ninja turtles',
    'twd': 'the walking dead'
}

# ComicVine doesn't have the language of a volume, and the description of
# foreign editions doesn't always mention it. Only publishers that (practically)
# never publish in English are listed.
_foreign_publishers = {
    'abril', 'akita shoten', 'altraverse', 'apart forlag', 'arboris',
    'aredit artima', 'asahi sonorama', 'asukashinsha', 'atlas contact',
    'bamboo', 'bb art', 'bladkompaniet as', 'bragelonne', 'bsv williams',
    'bunte dimensionen', 'carlsen comics', 'centerforlaget',
    'classics williams', 'comicplus', 'comics centrum', 'comix art', 'crew',
    'cross cult', 'daewon ci', 'dani books', 'dargaud', 'dargaud benelux',
    'darkwood', 'de vliegende hollander', 'debols llo', 'delcourt',
    'dino comics', 'dupuis', 'edifumetto', 'egmont comics', 'egmont ehapa',
    'egmont estonia', 'egmont publishing a s', 'elvifrance', 'enterbrain',
    'epix', 'epucol', 'extrem erfolgreich enterprises', 'fibra',
    'fluide glacial', 'fujimi shobo', 'futabasha', 'futuropolis',
    'g floy studio', 'geillustreerde pers', 'glenat spain', 'goldmann',
    'haksan', 'hakusensha', 'hemmets journal ab', 'heyne', 'hicomics',
    'hjemmet', 'houbunsha', 'id komiks', 'jade dynasty', 'juniorpress bv',
    'kadokawa shoten', 'kennes', 'kobunsha', 'kodansha', 'kult editionen',
    'le lombard', 'le temeraire', 'leed publishing', 'les humanoides associes',
    'media factory', 'mg publishing', 'nasha idea', 'nihon bungeisha',
    'ovni press', 'panini comics', 'pika edition', 'planeta deagostini',
    'play press', 'reprodukt', 'sage sagedition', 'saldapress',
    'salleck publications', 'sandawe', 'satellitforlaget', 'semic',
    'semic press', 'semic press ab', 'semic sa', 'shogakukan',
    'shonen gahosha', 'shueisha', 'siam inter', 'silvester strips', 'soleil',
    'splitter', 'system comics', 'takeshobo', 'tm semic', 'tokyopop gmbh',
    'tong li', 'unicorn comics cz', 'urban comics', 'vjesnik', 'volksverlag',
    'white unicorn'
}
_foreign_publisher_words = {
    'brasil', 'ediciones', 'editora', 'editore', 'editorial', 'editoriale',
    'editrice', 'edizioni', 'espana', 'forlag', 'france', 'italia', 'polska',
    'uitgeverij', 'verlag'
}

_languages = (
    'argentin(?:e|ian)|brazilian|bulgarian|catalan|chinese|croatian|czech|'
    'danish|dutch|estonian|finnish|flemish|french|german|greek|hungarian|'
    'icelandic|indonesian|italian|japanese|korean|mexican|norwegian|polish|'
    'portuguese|romanian|russian|serbian|slovak|slovenian|spanish|swedish|'
    'thai|turkish|ukrainian|yugoslavian'
)
_countries = (
    'argentina|belgium|brazil|china|croatia|denmark|danmark|finland|france|'
    'germany|greece|hungary|italy|japan|mexico|norway|poland|portugal|russia|'
    'spain|sweden|the netherlands|turkey'
)
# Descriptions of foreign editions say so right away: "German translation of
# Batman.", "Published by the Brazilian wing of Panini Comics.", "Mexican
# publication.", "Series of French collections.", "Batman comics from Italy."
# But not "English translation of the French edition." or "For the German
# translation, see ...".
_foreign_edition_regex = compile(
    r'^(?:(?!\benglish\b|\bfor the\b).){0,40}?(?:'
    rf'\b(?:{_languages})\b(?:\s\([^)]*\))?(?:[\s-]\w+){{0,2}}?[\s-]'
    r'(?:publications?|translations?|editions?|reprints?|collections?|'
    r'language|wing|version)\b|'
    rf'\bpublished in (?:{_countries}|{_languages})\b|'
    rf'\bfrom (?:{_countries})\.?$|'
    r'\bproper (?:chinese|japanese|korean|russian) title\b)|'
    rf'^(?:{_languages})(?: \w+)? (?:series|comics?|title)\.?$',
    IGNORECASE
)
_html_tag_regex = compile(r'<[^>]*>')

_cv_link_regex = compile(
    r'comicvine\.gamespot\.com/(?:[^/\s]+/)?4050-(\d+)', IGNORECASE
)
_file_extension_regex = compile(
    r'\.(?:cb[rzt7]|zip|rar|7z|pdf|epub)$', IGNORECASE
)
_bracketed_year_regex = compile(r'[(\[]\s*((?:19|20)\d{2})\b[^)\]]*[)\]]')
_brackets_regex = compile(r'\([^)]*\)|\[[^\]]*\]')
_issue_regex = compile(r'\s#\s?(\d{1,4})(?:\.\d+)?\b.*$|\s(0\d{1,3})$')
_volume_regex = compile(
    r'\s(?:v|vol\.?|volume)\s?(\d{1,3})$', IGNORECASE
)
_trailing_year_regex = compile(r'\s((?:19[3-9]|20[0-4])\d)$')
# Without the single letters, as those can be a real one ("X-Men")
_roman_numerals = {
    'ii': '2', 'iii': '3', 'iv': '4', 'vi': '6', 'vii': '7', 'viii': '8',
    'ix': '9', 'xi': '11', 'xii': '12', 'xiii': '13'
}
_joined_regex = compile(r'(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])', IGNORECASE)


@dataclass(frozen=True)
class VolumeQuery:
    title: str
    "The title to look for, without the details below"

    year: Union[int, None] = None
    "The year in the query: when the volume started, or an issue came out"

    volume_number: Union[int, None] = None

    issue_number: Union[int, None] = None

    full_title: Union[str, None] = None
    """The title including the year, if the year could be part of the title
    ("Wonder Woman 1984")"""


def extract_cv_volume_id(query: str) -> Union[str, None]:
    """Get the ComicVine ID out of a query, if it is one.

    Args:
        query (str): The query, like `4050-796`, `cv:796` or the link of a
            volume's page on ComicVine.

    Returns:
        Union[str, None]: The ID in a format that the CV ID helpers understand,
            or `None` if the query is a title.
    """
    query = query.strip()
    link = _cv_link_regex.search(query)
    if link:
        return f'4050-{link.group(1)}'
    if query.lower().startswith(('4050-', 'cv:')):
        return query.lower().replace(' ', '')
    return None


def parse_volume_query(query: str) -> VolumeQuery:
    """Split a query into a title and the details that were typed along with it,
    like in `Batman (2016)`, `batman 2016`, `Batman vol 3` and
    `Batman 012 (2016) (digital).cbz`.

    Args:
        query (str): The query as typed.

    Returns:
        VolumeQuery: The parts of the query.
    """
    original = ' '.join(query.split())
    title = _file_extension_regex.sub('', original).replace('_', ' ')

    year = volume_number = issue_number = full_title = None

    bracketed_year = _bracketed_year_regex.search(title)
    if bracketed_year:
        year = int(bracketed_year.group(1))
    title = ' '.join(_brackets_regex.sub(' ', title).split())

    issue = _issue_regex.search(title)
    if issue:
        issue_number = int(issue.group(1) or issue.group(2))
        title = title[:issue.start()].rstrip(' -,')

    if year is None:
        trailing_year = _trailing_year_regex.search(title)
        if trailing_year:
            year = int(trailing_year.group(1))
            full_title = title
            title = title[:trailing_year.start()].rstrip(' -,')

    volume = _volume_regex.search(title)
    if volume:
        volume_number = int(volume.group(1))
        title = title[:volume.start()].rstrip(' -,')

    if not title:
        return VolumeQuery(original)

    return VolumeQuery(title, year, volume_number, issue_number, full_title)


def separate_joined_words(title: str) -> str:
    """Put a space between letters and digits that are attached to each other.
    ComicVine sees "Gen13" and "Gen 13" as different words and lists volumes
    under both.

    Args:
        title (str): The title.

    Returns:
        str: The title with the letters and digits apart.
    """
    return _joined_regex.sub(' ', title)


def expand_abbreviation(title: str) -> Union[str, None]:
    """Get the title that an abbreviation stands for.

    Args:
        title (str): The title, like "TMNT".

    Returns:
        Union[str, None]: The full title, or `None` if the title isn't a known
            abbreviation.
    """
    return _abbreviations.get(''.join(_get_words(title)))


@lru_cache(maxsize=1024)
def is_foreign_publisher(publisher: str) -> bool:
    """Whether a publisher is known to publish in another language than English.

    Args:
        publisher (str): The name of the publisher.

    Returns:
        bool: Whether it is.
    """
    words = _get_words(publisher.replace('.', ''))
    return (
        ' '.join(words) in _foreign_publishers
        or not _foreign_publisher_words.isdisjoint(words)
        # "Éditions Glénat", but not "... Editions"
        or words[:1] == ('editions',)
    )


def is_foreign_edition(
    publisher: Union[str, None],
    *descriptions: Union[str, None]
) -> bool:
    """Whether a volume is published in another language than English.

    Args:
        publisher (Union[str, None]): The name of the publisher.
        *descriptions (Union[str, None]): The texts that describe the volume,
            as text or HTML.

    Returns:
        bool: Whether it is, as far as can be told.
    """
    if is_foreign_publisher(publisher or ''):
        return True

    return any(
        _foreign_edition_regex.match(' '.join(
            _html_tag_regex.sub(' ', description[:1000]).split()
        ))
        for description in descriptions
        if description
    )


@lru_cache(maxsize=8192)
def _get_words(title: str) -> Tuple[str, ...]:
    """Split a title into words, without case, accents and punctuation."""
    title = fully_normalise_string(title).lower().replace("'", '')
    return tuple(
        ''.join(c if c.isalnum() else ' ' for c in title).split()
    )


def _get_key_words(title: str) -> Tuple[str, ...]:
    """Get the words of a title that matter, with numbers in digits."""
    return tuple(
        _roman_numerals.get(word, word)
        for word in _get_words(title)
        if word not in _articles
    )


def _word_similarity(query_word: str, title_word: str) -> float:
    """Rate how likely it is that two words are the same one, from 0 to 1."""
    if query_word == title_word:
        return 1.0
    if len(query_word) < 3 or len(title_word) < 3:
        return 0.0
    if title_word.startswith(query_word):
        # Word that isn't typed completely
        return 0.9
    if query_word.isdigit() or title_word.isdigit():
        return 0.0
    ratio = SequenceMatcher(None, query_word, title_word).ratio()
    return ratio if ratio >= 0.75 else 0.0


def _match_words(
    query_words: Tuple[str, ...],
    title_words: Tuple[str, ...],
    publisher_words: Tuple[str, ...]
) -> Tuple[float, float]:
    """Find the words of the query in the title, also when words are written
    together in one and apart in the other ("Spiderman" and "Spider-Man").

    Returns:
        Tuple[float, float]: The part of the query that is found, and the part
            of the title that the query covers. The latter is lower when the
            words are in a different order.
    """
    found: List[float] = []
    covered: List[int] = []
    index = 0
    while index < len(query_words):
        word = query_words[index]
        pair = ''.join(query_words[index:index + 2])

        if (
            index + 1 < len(query_words)
            and word not in title_words
            and pair in title_words
        ):
            covered.append(title_words.index(pair))
            found += [1.0, 1.0]
            index += 2
            continue

        best, best_positions = 0.0, ()
        for position, title_word in enumerate(title_words):
            similarity = _word_similarity(word, title_word)
            if similarity > best:
                best, best_positions = similarity, (position,)

            joined = ''.join(title_words[position:position + 2])
            if joined != title_word:
                similarity = _word_similarity(word, joined)
                # The start of a joined pair is already seen as a single word
                if similarity > best and not title_word.startswith(word):
                    best, best_positions = similarity, (position, position + 1)

        if best < 1.0 and word in publisher_words and len(query_words) > 1:
            # Publisher typed along with the title ("image invincible")
            index += 1
            continue

        covered.extend(best_positions)
        found.append(best)
        index += 1

    if not found or not title_words:
        return 0.0, 0.0

    coverage = len(set(covered)) / len(title_words)
    if covered != sorted(covered):
        coverage *= 0.75

    return sum(found) / len(found), coverage


def score_title(
    query: str,
    title: str,
    publisher: Union[str, None] = None
) -> float:
    """Rate how well a title fits the title that is searched for.

    Args:
        query (str): The title that is searched for.
        title (str): The title of the search result.
        publisher (Union[str, None], optional): The publisher of the search
            result, as it can be part of the query.
            Defaults to None.

    Returns:
        float: From 0 (nothing in common) to 100 (same title).
    """
    query_words, title_words = _get_words(query), _get_words(title)
    if not query_words or not title_words:
        return 0.0

    query_compact, title_compact = ''.join(query_words), ''.join(title_words)
    if query_compact == title_compact:
        return 100.0

    query_key, title_key = _get_key_words(query), _get_key_words(title)
    if not query_key or not title_key:
        return 0.0

    if ''.join(query_key) == ''.join(title_key):
        return 98.0

    found, covered = _match_words(
        query_key, title_key, _get_words(publisher or '')
    )
    if found >= 0.75:
        score = 60 + 36 * covered * found - 60 * (1 - found)
    else:
        score = 55 * found

    # Typos that change where words start and end
    ratio = SequenceMatcher(None, query_compact, title_compact).ratio()
    if ratio >= 0.8:
        score = max(score, 90 * ratio)

    return score


def _score_volume_title(title: str, volume: VolumeMetadata) -> float:
    """Rate how well the title or an alias of a volume fits a title."""
    return max(
        score_title(title, volume['title'], volume['publisher']),
        *(
            # Not above a volume that really has the title
            score_title(title, alias) - 4
            for alias in volume['aliases']
        ),
        0.0
    )


def has_good_title(query: VolumeQuery, volumes: List[VolumeMetadata]) -> bool:
    """Whether any of the volumes has the title that is searched for, apart
    from a typo or a missing word.

    Args:
        query (VolumeQuery): What is searched for.
        volumes (List[VolumeMetadata]): The search results.

    Returns:
        bool: Whether there is one.
    """
    return any(
        _score_volume_title(query.title, volume) >= GOOD_TITLE_SCORE
        for volume in volumes
        if not volume['translated']
    )


def get_misspelled_word(
    title: str,
    volumes: List[VolumeMetadata]
) -> Union[str, None]:
    """Find the word in the title that is probably misspelled. ComicVine only
    returns volumes with the exact words, so that is a word that isn't in any of
    the search results.

    Args:
        title (str): The title that was searched for.
        volumes (List[VolumeMetadata]): All search results for the title.

    Returns:
        Union[str, None]: The longest one of such words, or `None` if there
            aren't any (that are long enough to do something with).
    """
    found_names = {
        ''.join(_get_words(name))
        for volume in volumes
        for name in (volume['title'], *volume['aliases'])
    }
    return max(
        (
            word
            for word in _get_words(title)
            if len(word) >= 5
            and not word.isdigit()
            and not any(word in name for name in found_names)
        ),
        key=len,
        default=None
    )


def _score_volume(
    query: VolumeQuery,
    volume: VolumeMetadata
) -> Tuple[VolumeMatch, float]:
    """Rate how likely it is that a volume is the one that is searched for."""
    title_score = _score_volume_title(query.title, volume)
    long_title = expand_abbreviation(query.title)
    if long_title:
        title_score = max(title_score, _score_volume_title(long_title, volume))

    year_in_title = False
    if query.full_title:
        full_title_score = _score_volume_title(query.full_title, volume)
        if full_title_score >= EXACT_TITLE_SCORE:
            title_score = full_title_score
            year_in_title = True

    if title_score < CLOSE_TITLE_SCORE:
        match = VolumeMatch.LOOSE
    elif volume['translated']:
        match = VolumeMatch.FOREIGN
    elif title_score < EXACT_TITLE_SCORE:
        match = VolumeMatch.CLOSE
    else:
        match = VolumeMatch.EXACT

    issue_count = volume['issue_count']
    score = title_score + 4 * log10(issue_count + 1)

    if year_in_title:
        score += 20
    elif query.year is not None and volume['year'] is not None:
        years_later = query.year - volume['year']
        if years_later == 0:
            score += 20
        elif abs(years_later) == 1:
            score += 10
        elif 0 < years_later <= issue_count / 8:
            # Long-running volume that was still coming out in that year
            score += 6
        else:
            score -= 8

    if query.volume_number is not None:
        if query.volume_number == volume['volume_number']:
            score += 10

    if query.issue_number is not None and query.issue_number > issue_count:
        score -= 8

    return match, score


def rank_volumes(
    query: VolumeQuery,
    volumes: List[VolumeMetadata]
) -> List[VolumeMetadata]:
    """Sort search results with the most likely one first, and note for each
    one how well its title matches.

    Args:
        query (VolumeQuery): What is searched for.
        volumes (List[VolumeMetadata]): The search results.

    Returns:
        List[VolumeMetadata]: The sorted results, with `match` set.
    """
    rated: List[Tuple[int, float, Dict[str, Any]]] = []
    for volume in volumes:
        match, score = _score_volume(query, volume)
        rated.append((
            _match_order[match], -score, {**volume, 'match': match.value}
        ))

    rated.sort(key=lambda r: r[:2])
    return [r[2] for r in rated] # type: ignore


def put_series_parts_first(
    query: VolumeQuery,
    volumes: List[VolumeMetadata]
) -> List[VolumeMetadata]:
    """Some series don't have a volume with just their name, but a set of
    volumes with each their own subtitle, like "Hellboy: Seed of Destruction".
    If that is what is searched for, put those first, in order of release.

    Args:
        query (VolumeQuery): What is searched for.
        volumes (List[VolumeMetadata]): The ranked search results.

    Returns:
        List[VolumeMetadata]: The search results, with the volumes that are a
            part of the series noted as an exact match.
    """
    if query.year is not None or any(
        volume['match'] == VolumeMatch.EXACT.value
        and volume['issue_count'] > 1
        for volume in volumes
    ):
        return volumes

    title_key = _get_key_words(query.title)
    parts: Dict[Union[str, None], List[VolumeMetadata]] = {}
    for volume in volumes:
        if (
            volume['match'] == VolumeMatch.CLOSE.value
            and volume['issue_count'] > 1
            and _get_key_words(volume['title'])[:len(title_key)] == title_key
        ):
            parts.setdefault(volume['publisher'], []).append(volume)

    series = max(parts.values(), key=len, default=[])
    if len(series) < 3:
        return volumes

    series_ids = {volume['comicvine_id'] for volume in series}
    return [
        *(
            {**volume, 'match': VolumeMatch.EXACT.value}
            for volume in sorted(series, key=lambda v: v['year'] or 9999)
        ),
        *(v for v in volumes if v['comicvine_id'] not in series_ids)
    ] # type: ignore
