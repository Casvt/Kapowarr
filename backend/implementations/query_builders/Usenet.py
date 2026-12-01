# -*- coding: utf-8 -*-

"""
Query builder for usenet (Newznab) indexers. Newznab search engines match
whole words, so punctuation like '#' and '()' is left out, and issue numbers
are also searched zero-padded (e.g. '001'), as that's how most usenet
releases are named.
"""

from typing import List, Union

from backend.base.definitions import (DownloadType, QueryBuilder, QueryKeys,
                                      SearchAction, SearchQuery,
                                      SpecialVersion)
from backend.implementations.query_builder_manager import QueryBuilders

TPB_FORMATS = (
    "{title} Vol {volume_number} {year}",
    "{title} Vol {volume_number}",
    "{title} {year}",
    "{title}"
)

VAI_FORMATS = (
    "{title} {year}",
    "{title}"
)

VOLUME_FORMATS = (
    "{title} {year}",
    "{title}"
)

SPECIFIC_ISSUE_FORMATS = (
    "{title} {padded_issue_number}",
    "{title} {issue_number}",
)

GENERAL_ISSUE_FORMATS = SPECIFIC_ISSUE_FORMATS + ("{title}",)


def _pad_issue_number(issue_number: Union[str, None]) -> Union[str, None]:
    """Zero-pad an issue number to three digits, if it's a plain number.

    Args:
        issue_number (Union[str, None]): The issue number.

    Returns:
        Union[str, None]: The padded issue number, or the original value if
            it's not a plain number.
    """
    if issue_number is None:
        return None

    if issue_number.isdigit():
        return issue_number.zfill(3)

    whole, dot, fraction = issue_number.partition('.')
    if dot and whole.isdigit() and fraction.isdigit():
        return whole.zfill(3) + dot + fraction

    return issue_number


@QueryBuilders.register_builder(DownloadType.USENET)
class UsenetQueryBuilder(QueryBuilder):
    # A title search already returns all releases of a series, and most
    # indexers only allow ~100 API calls a day.
    max_individual_issue_searches = 5

    def next_query(
        self,
        search_action: SearchAction,
        query_keys: QueryKeys
    ) -> SearchQuery:
        super()._update_state(search_action)

        queries: tuple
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

        padded = _pad_issue_number(query_keys.issue_number)
        if padded == query_keys.issue_number:
            # Padding makes no difference, so skip the duplicate query
            queries = tuple(
                q for q in queries if '{padded_issue_number}' not in q
            )

        query = queries[self.query_variation_index]

        if query_keys.year is None:
            query = query.replace('{year}', '')

        result = query.format(
            title=_clean_title(query_keys.titles[self.alias_index]),
            year=query_keys.year,
            volume_number=query_keys.volume_number,
            issue_number=query_keys.issue_number,
            padded_issue_number=padded
        )

        return {
            "query": ' '.join(result.split()),
            "page": self.page,
            "total_available_variations": len(queries)
        }


def _clean_title(title: str) -> str:
    """Remove characters from a title that hinder Newznab word searches.

    Args:
        title (str): The title.

    Returns:
        str: The cleaned title.
    """
    remove: List[str] = ['#', '(', ')', ':', '!', '?', ',', '"']
    for char in remove:
        title = title.replace(char, ' ')
    return ' '.join(title.split())
