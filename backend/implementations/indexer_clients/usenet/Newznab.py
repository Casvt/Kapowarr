# -*- coding: utf-8 -*-

"""
Newznab indexer client. Works with any Newznab compatible API, like
NZBHydra2, Prowlarr, NZBGeek, DrunkenSlug, etc.
"""

from asyncio import run
from collections import OrderedDict
from datetime import datetime
from email.utils import parsedate_to_datetime
from re import compile
from typing import Any, Dict, List, Tuple, Union
from xml.etree.ElementTree import Element, ParseError, fromstring

from aiohttp import ClientError

from backend.base.custom_exceptions import ClientNotWorking, CredentialInvalid
from backend.base.definitions import (BrokenClientReason, DownloadType,
                                      IndexerClientField as ICF, QueryResult,
                                      SearchQuery, SearchResultData)
from backend.base.file_extraction import extract_filename_data
from backend.base.helpers import AsyncSession
from backend.base.logging import LOGGER
from backend.implementations.indexer_client_manager import (BaseIndexerClient,
                                                            IndexerClients)

COMICS_CATEGORY = "7030"
"The standard Newznab category for comics (Books > Comics)"

RELEASE_TITLES_LIMIT = 5000
"The maximum amount of release titles to remember"

PAGE_SIZE = 100

DISCOVER_MAX_PAGES = 5
"The maximum amount of pages to fetch during an RSS sync"

LAST_DISCOVERED: Dict[int, datetime] = {}
"""
Indexer ID -> publish date of the newest release seen during the previous RSS
sync. Used to only fetch more pages when needed.
"""

bare_year = compile(r'(?<=\s)(?:19|20)\d{2}(?=\s|$)')

AUTH_ERROR_CODES = ("100", "101", "102")
"Newznab error codes for incorrect/suspended/insufficient credentials"

LIMIT_ERROR_CODES = ("429", "500", "501")
"Newznab error codes for reaching the request/download limit"

RELEASE_TITLES: "OrderedDict[str, Tuple[str, int]]" = OrderedDict()
"""
Cache of NZB link -> (release title, size). Filled while searching, so that
the download prepper knows the release title of a link without having to
grab the NZB (which counts towards the API limit of most indexers). Only the
most recent `RELEASE_TITLES_LIMIT` entries are kept.
"""


def remember_release_title(link: str, title: str, size: int) -> None:
    """Add a release to the release title cache, removing the oldest entries
    if the cache is full.

    Args:
        link (str): The NZB link.
        title (str): The (cleaned) release title.
        size (int): The size of the release.
    """
    RELEASE_TITLES[link] = (title, size)
    RELEASE_TITLES.move_to_end(link)
    while len(RELEASE_TITLES) > RELEASE_TITLES_LIMIT:
        RELEASE_TITLES.popitem(last=False)
    return


def parse_categories(categories: Union[str, None]) -> str:
    """Get the categories to search in.

    Args:
        categories (Union[str, None]): The categories the user set.

    Returns:
        str: The comma separated categories (default is comics).
    """
    return categories or COMICS_CATEGORY


def _local_name(element: Element) -> str:
    "Get the tag name of an element without the XML namespace"
    return element.tag.rsplit('}', 1)[-1]


def _clean_release_title(title: str) -> str:
    """Usenet release names often use dots or underscores instead of spaces.
    Convert them so that the filename extractor can understand the title.

    Args:
        title (str): The release title.

    Returns:
        str: The cleaned title.
    """
    title = title.strip()
    if ' ' not in title:
        title = title.replace('.', ' ').replace('_', ' ')

    if '(' not in title:
        # Scene style naming (e.g. 'Batman 001 2016 Digital'). The filename
        # extractor only recognises years in brackets, so add them to the
        # last year-like word (the first word is part of the series title).
        years = list(bare_year.finditer(title))
        if years:
            y = years[-1]
            title = f'{title[:y.start()]}({y.group(0)}){title[y.end():]}'

    return ' '.join(title.split())


def _parse_response(
    xml: str
) -> Tuple[List[Dict[str, Any]], Union[int, None], Union[int, None]]:
    """Parse a Newznab RSS/XML search response.

    Args:
        xml (str): The response body.

    Raises:
        CredentialInvalid: The API key is invalid.
        ClientNotWorking: The response is an error (reason is RATE_LIMITED
            when the API limit is reached) or couldn't be parsed.

    Returns:
        Tuple[List[Dict[str, Any]], Union[int, None], Union[int, None]]:
            The items (title, link, size, web_link, pub_date),
            the offset and the total amount of results (if supplied).
    """
    try:
        root = fromstring(xml)
    except ParseError:
        raise ClientNotWorking(BrokenClientReason.FAILED_PROCESSING_RESPONSE)

    if _local_name(root) == 'error':
        code = root.get('code', '')
        LOGGER.error(
            "Newznab indexer returned error %s: %s",
            code, root.get('description')
        )
        if code in AUTH_ERROR_CODES:
            raise CredentialInvalid
        if code in LIMIT_ERROR_CODES:
            raise ClientNotWorking(BrokenClientReason.RATE_LIMITED)
        raise ClientNotWorking(BrokenClientReason.FAILED_PROCESSING_RESPONSE)

    if _local_name(root) != 'rss':
        raise ClientNotWorking(BrokenClientReason.FAILED_PROCESSING_RESPONSE)

    offset, total = None, None
    items: List[Dict[str, Any]] = []
    for el in root.iter():
        name = _local_name(el)
        if name == 'response':
            try:
                offset = int(el.get('offset', ''))
                total = int(el.get('total', ''))
            except ValueError:
                pass
            continue

        if name != 'item':
            continue

        item: Dict[str, Any] = {
            'title': None,
            'link': None,
            'size': -1,
            'web_link': None,
            'pub_date': None
        }
        for child in el:
            cname = _local_name(child)
            if cname == 'title':
                item['title'] = (child.text or '').strip()

            elif cname == 'link':
                item['link'] = (child.text or '').strip()

            elif cname == 'comments':
                item['web_link'] = (child.text or '').split('#')[0].strip()

            elif cname == 'pubDate' and child.text:
                try:
                    item['pub_date'] = (
                        parsedate_to_datetime(child.text.strip())
                        .astimezone()
                        .replace(tzinfo=None)
                    )
                except (TypeError, ValueError):
                    pass

            elif cname == 'enclosure':
                if not item['link']:
                    item['link'] = child.get('url')
                if item['size'] == -1 and (child.get('length') or '').isdigit():
                    item['size'] = int(child.get('length') or -1)

            elif cname == 'attr' and child.get('name') == 'size':
                if (child.get('value') or '').isdigit():
                    item['size'] = int(child.get('value') or -1)

        if item['title'] and item['link']:
            items.append(item)

    return items, offset, total


@IndexerClients.register_client(
    DownloadType.USENET, 'Newznab',
    (ICF.TITLE, ICF.ENABLED, ICF.URL, ICF.API_KEY, ICF.CATEGORIES),
    allow_multiple_instances=True
)
class NewznabIndexer(BaseIndexerClient):
    def __init__(self, indexer_id: int) -> None:
        super().__init__(indexer_id)
        self.session: Union[AsyncSession, None] = None
        self._last_total: Union[int, None] = None
        return

    @staticmethod
    def _api_url(url: str) -> str:
        "Get the API endpoint from the URL the user entered"
        url = url.rstrip('/')
        if url.endswith('/api'):
            return url
        return url + '/api'

    def _format_results(
        self,
        items: List[Dict[str, Any]]
    ) -> List[SearchResultData]:
        results: List[SearchResultData] = []
        for item in items:
            title = _clean_release_title(item['title'])
            remember_release_title(item['link'], title, item['size'])
            results.append({
                **extract_filename_data(
                    title,
                    assume_volume_number=False,
                    fix_year=True
                ),
                "link": item['link'],
                "display_title": title,
                "size": item['size'],
                "indexer_id": self._id,
                "indexer_title": self._title
            })
        return results

    async def _request(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Make an API request and parse the response. Problems are
        remembered, so that they can be shown to the user, and result in no
        items.

        Args:
            params (Dict[str, Any]): The parameters of the request.

        Returns:
            List[Dict[str, Any]]: The items in the response.
        """
        if not self.session:
            self.session = AsyncSession()

        try:
            async with self.session.get(
                self._api_url(self._url),
                params={
                    **params,
                    "apikey": self._api_key or '',
                    "o": "xml"
                }
            ) as response:
                status = response.status
                body = await response.text()

        except ClientError:
            # Also includes exhausting retries on 429 and 5xx
            self._report_error(BrokenClientReason.CONNECTION_ERROR)
            return []

        try:
            items, _, self._last_total = _parse_response(body)

        except CredentialInvalid:
            self._report_error('invalid_credentials')
            return []

        except ClientNotWorking as e:
            if status in (401, 403):
                self._report_error('invalid_credentials')
            else:
                self._report_error(e.reason)
            return []

        self._clear_error()
        return items

    async def search(self, query: SearchQuery) -> QueryResult:
        offset = (query['page'] - 1) * PAGE_SIZE
        self._last_total = None
        items = await self._request({
            "t": "search",
            "q": query['query'],
            "cat": parse_categories(self._categories),
            "limit": PAGE_SIZE,
            "offset": offset
        })

        if self._last_total is not None:
            next_page_available = offset + len(items) < self._last_total
        else:
            next_page_available = len(items) >= PAGE_SIZE

        return QueryResult(
            self._format_results(items),
            next_page_available=next_page_available and len(items) > 0
        )

    async def discover(self, last_check: datetime) -> List[SearchResultData]:
        # Fetch pages until we reach releases that we've already seen, so
        # that nothing is missed on busy days (e.g. new comic day), while a
        # quiet day only costs one API call.
        seen_until = max(last_check, LAST_DISCOVERED.get(self._id, last_check))
        items: List[Dict[str, Any]] = []
        for page in range(DISCOVER_MAX_PAGES):
            self._last_total = None
            page_items = await self._request({
                "t": "search",
                "cat": parse_categories(self._categories),
                "limit": PAGE_SIZE,
                "offset": page * PAGE_SIZE
            })
            items.extend(page_items)

            dates = [i['pub_date'] for i in page_items if i['pub_date']]
            if (
                len(page_items) < PAGE_SIZE
                or not dates
                or min(dates) <= seen_until
                or (
                    self._last_total is not None
                    and (page + 1) * PAGE_SIZE >= self._last_total
                )
            ):
                break

        dates = [i['pub_date'] for i in items if i['pub_date']]
        if dates:
            LAST_DISCOVERED[self._id] = max(dates)

        return self._format_results([
            item
            for item in items
            if item['pub_date'] is None or item['pub_date'] > last_check
        ])

    async def shutdown(self) -> None:
        if self.session:
            await self.session.close()
            self.session = None
        return

    @classmethod
    async def __test(
        cls,
        url: str,
        api_key: Union[str, None],
        categories: Union[str, None]
    ) -> None:
        async with AsyncSession() as session:
            try:
                response = await session.get(
                    cls._api_url(url),
                    params={
                        "t": "search",
                        "cat": parse_categories(categories),
                        "limit": 1,
                        "apikey": api_key or '',
                        "o": "xml"
                    }
                )
                if response.status in (401, 403):
                    raise CredentialInvalid
                body = await response.text()

            except ClientError:
                raise ClientNotWorking(BrokenClientReason.CONNECTION_ERROR)

        try:
            _parse_response(body)
        except ClientNotWorking as e:
            if e.reason == BrokenClientReason.RATE_LIMITED:
                raise
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)
        return

    @classmethod
    def test(cls, url: str, **extra_fields: Any) -> None:
        run(cls.__test(
            url,
            extra_fields.get(ICF.API_KEY.value),
            extra_fields.get(ICF.CATEGORIES.value)
        ))
        return
