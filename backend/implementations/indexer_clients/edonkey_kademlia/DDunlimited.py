# -*- coding: utf-8 -*-

from asyncio import create_task, gather, run
from datetime import datetime
from re import IGNORECASE, compile
from typing import Any, Dict, List, Union
from urllib.parse import unquote_plus

from aiohttp import ClientError, FormData
from bs4 import BeautifulSoup

from backend.base.custom_exceptions import ClientNotWorking, CredentialInvalid
from backend.base.definitions import (BrokenClientReason, DownloadType,
                                      IndexerClientField as ICF, QueryResult,
                                      SearchQuery, SearchResultData)
from backend.base.file_extraction import extract_filename_data
from backend.base.helpers import AsyncSession, first_of_range, normalize_size
from backend.implementations.indexer_client_manager import (BaseIndexerClient,
                                                            IndexerClients)
from backend.implementations.matching import match_title

size_regex = compile(r"\[(\d+(?:\.\d+)?\s*[a-z]{2,3})\]$", IGNORECASE)


@IndexerClients.register_client(
    DownloadType.EDONKEY_KADEMLIA, 'DDunlimited',
    (
        ICF.TITLE, ICF.ENABLED, ICF.URL,
        ICF.USERNAME, ICF.PASSWORD
    ),
    allow_multiple_instances=False
)
class DDunlimitedIndexer(BaseIndexerClient):
    def __init__(self, indexer_id: int) -> None:
        super().__init__(indexer_id)
        self.ssn: Union[AsyncSession, None] = None
        self.series_list: Union[Dict[str, str], None] = None
        return

    @staticmethod
    async def _login(
        base_url: str,
        username: str,
        password: str
    ) -> AsyncSession:
        ssn = AsyncSession()

        form = FormData()
        form.add_field('username', username)
        form.add_field('password', password)
        form.add_field('redirect', 'index.php')
        form.add_field('login', 'Login')

        try:
            response = await ssn.post(
                f'{base_url}/ucp.php',
                params={'mode': 'login'},
                data=form
            )
            html = await response.text()
            is_ddunlimited = "ddunlimited" in html
            if not is_ddunlimited:
                raise ClientNotWorking(
                    BrokenClientReason.NOT_CLIENT_INSTANCE
                )

        except ClientError:
            raise ClientNotWorking(
                BrokenClientReason.CONNECTION_ERROR
            )

        if response.status == 403:
            raise ClientNotWorking(
                BrokenClientReason.ACCESS_DENIED
            )

        if "/ucp.php" in str(response.real_url):
            raise CredentialInvalid

        return ssn

    async def _get_session(self) -> AsyncSession:
        if self.ssn is None:
            self.ssn = await self._login(
                self._url, self._username or '', self._password or ''
            )
        return self.ssn

    async def _fetch_topic(self, topic_id: str) -> str:
        ssn = await self._get_session()
        return await ssn.get_text(
            f'{self._url}/viewtopic.php?t={topic_id}',
            quiet_fail=True
        )

    async def _get_series_list(self) -> Dict[str, str]:
        if self.series_list is None:
            pages = await gather(*(
                create_task(self._fetch_topic(t))
                for t in ('3639202', '3639235')
            ))

            self.series_list = {}
            for page in pages:
                if not page:
                    continue
                soup = BeautifulSoup(page, 'html.parser')
                for r in soup.select('a.postlink-local'):
                    link: str = first_of_range(r.get("href") or "")
                    self.series_list[
                        r.get_text().split("(")[0].strip()
                    ] = link.split('t=')[-1]

        return self.series_list

    async def search(self, query: SearchQuery) -> QueryResult:
        # await self._get_session()
        series_list = await self._get_series_list()
        queried_series = extract_filename_data(query['query'])['series']

        formatted_results: List[SearchResultData] = []
        for series in series_list:
            if not match_title(queried_series, series):
                continue
            series_output = BeautifulSoup(
                await self._fetch_topic(series_list[series]),
                'html.parser'
            )
            for link_el in series_output.select('a[href^="ed2k://|file|"]'):
                link: str = first_of_range(link_el["href"] or "")
                title = unquote_plus(link_el.get_text())
                size_match = size_regex.search(title)
                if size_match:
                    title = title[:size_match.start(0)].strip()
                    size = normalize_size(size_match.group(1))
                else:
                    size = -1

                formatted_results.append({
                    **extract_filename_data(
                        title,
                        assume_volume_number=False,
                        fix_year=True
                    ),
                    "link": unquote_plus(link),
                    "web_link": f'{self._url}/viewtopic.php?t={series_list[series]}',
                    "display_title": title,
                    "size": size,
                    "indexer_id": self._id,
                    "indexer_title": self._title,
                    "seeders": None,
                    "leechers": None
                })

        return QueryResult(
            formatted_results,
            next_page_available=False
        )

    async def discover(self, last_check: datetime) -> List[SearchResultData]:
        return []

    async def shutdown(self) -> None:
        if self.ssn:
            await self.ssn.get(
                f'{self._url}/ucp.php',
                params={'mode': 'logout'}
            )
            await self.ssn.close()
        return

    @classmethod
    def test(cls, url: str, **extra_fields: Any) -> None:
        username: str = extra_fields["username"]
        password: str = extra_fields["password"]

        async def _test():
            ssn = await cls._login(url, username, password)
            await ssn.close()
            return

        run(_test())
