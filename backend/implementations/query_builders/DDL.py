# -*- coding: utf-8 -*-

from re import compile
from typing import Union

from backend.base.definitions import (DownloadType, QueryBuilder,
                                      QueryKeys, SearchAction, SearchQuery,
                                      SpecialVersion)
from backend.implementations.query_builder_manager import QueryBuilders

TPB_FORMATS = (
    "{title} Vol. {volume_number} ({year}) TPB",
    "{title} ({year}) TPB",
    "{title} Vol. {volume_number} TPB",
    "{title}"
)

VAI_FORMATS = (
    "{title} ({year})",
    "{title}"
)

VOLUME_FORMATS = (
    "{title} ({year})",
    "{title} Vol. {volume_number} ({year})",
    "{title} Vol. {volume_number}",
    "{title}"
)

SPECIFIC_ISSUE_FORMATS = (
    "{title} #{issue_number} ({issue_year})",
    "{title} #{issue_number}",
)

GENERAL_ISSUE_FORMATS = SPECIFIC_ISSUE_FORMATS + ("{title}",)

apostrophe_regex = compile(r"[\u2018\u2019'`]\w*")
query_punctuation_regex = compile(r"[:;,!?&\"()\[\]/\\]+|(?<!\S)[-\u2013\u2014](?!\S)")


def clean_query_title(title: str) -> str:
    """Make a title safe to use as a search query. Site searches (like
    WordPress) need every word in the query to appear in the post, so
    punctuation that the site may write differently (e.g. `Batman: Year One`
    vs `Batman - Year One`) would hide every result.

    Args:
        title (str): The title of the volume.

    Returns:
        str: The title without that punctuation.
    """
    # Keep only the part before an apostrophe ("Quinn's" -> "Quinn"), as
    # sites mix straight and curly apostrophes.
    title = apostrophe_regex.sub('', title)
    return ' '.join(query_punctuation_regex.sub(' ', title).split())


def _fill_in(
    query: str,
    placeholder: str,
    value: Union[int, str, None]
) -> str:
    """Fill a placeholder in, or remove it with its brackets if the value
    is unknown.
    """
    if value is None:
        return ' '.join(
            query.replace(f'({{{placeholder}}})', '').split()
        )
    return query.replace(f'{{{placeholder}}}', str(value))


@QueryBuilders.register_builder(DownloadType.DDL)
class DDLQueryBuilder(QueryBuilder):
    def next_query(
        self,
        search_action: SearchAction,
        query_keys: QueryKeys
    ) -> SearchQuery:
        super()._update_state(search_action)

        if query_keys.special_version == SpecialVersion.TPB:
            queries = TPB_FORMATS

        elif query_keys.special_version == SpecialVersion.VOLUME_AS_ISSUE:
            queries = VAI_FORMATS

        elif query_keys.issue_number is None:
            queries = VOLUME_FORMATS

        elif self.originally_volume_search:
            queries = SPECIFIC_ISSUE_FORMATS

        else:
            queries = GENERAL_ISSUE_FORMATS

        query = queries[self.query_variation_index]

        # Issues are posted with their own release year (Saga #61 is 2023),
        # not the year that the volume started.
        query = _fill_in(
            query, 'issue_year', query_keys.issue_year or query_keys.year
        )
        query = _fill_in(query, 'year', query_keys.year)

        result = query.format(
            title=clean_query_title(query_keys.titles[self.alias_index]),
            volume_number=query_keys.volume_number,
            issue_number=query_keys.issue_number
        )

        return {
            "query": result,
            "page": self.page,
            "total_available_variations": len(queries)
        }
