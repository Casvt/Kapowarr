# -*- coding: utf-8 -*-

"""
Search for volumes/issues and fetch metadata for them on ComicVine
"""

from asyncio import gather, run, sleep
from json import JSONDecodeError
from re import IGNORECASE, compile
from typing import Any, AsyncGenerator, Dict, Iterable, List, Sequence, Union

from aiohttp.client_exceptions import ClientError
from bs4 import BeautifulSoup, Tag

from backend.base.custom_exceptions import (CredentialInvalid,
                                            MetadataSourceDataEntryNotFound,
                                            MetadataSourceNotWorking,
                                            MetadataSourceRateLimitReached)
from backend.base.definitions import (BrokenMetadataSourceReason, Constants,
                                      ExtendedIssueFileMetadata, FilenameData,
                                      IssueMetadata, LibraryImportMatch,
                                      StatusType, T, VolumeMetadata)
from backend.base.file_extraction import (extract_issue_number,
                                          extract_volume_number, volume_regex)
from backend.base.helpers import (AsyncSession, Session, batched,
                                  first_of_range, force_range, force_suffix,
                                  normalise_string, normalise_year,
                                  to_full_string_cv_id, to_string_cv_id)
from backend.base.logging import LOGGER
from backend.implementations.matching import select_best_volume_result_for_file
from backend.internals.db import get_db
from backend.internals.settings import Settings
from backend.internals.status import StatusHandlers

# autopep8: off
preceding_volume_regex = compile(r'preceded by (?:<a[^>]*>)?(.*?)' + volume_regex.pattern, IGNORECASE)
continuing_volume_regex = compile(r'continued in (?:<a[^>]*>)?(.*?)' + volume_regex.pattern, IGNORECASE)
translation_regex = compile(
    r'^<p>\s*\w+(?<!English) publication(\.?</p>$|,\s| \(in the \w+(?<!English) language\)|, translates )|' +
    r'^<p>\s*published by the \w+(?<!English) wing of|' +
    r'^<p>\s*\w+(?<!English) translations? of|' +
    r'.*from \w+(?<!English)\.?</p>$|' +
    r'^<p>\s*publishes in \w+(?<!English)|' +
    r'^<p>\s*\w+(?<!English) language|' +
    r'^<p>\s*\w+(?<!English) edition of|' +
    r'^<p>\s*\w+(?<!English) reprint of|' +
    r'^<p>\s*\w+(?<!English) trade collection of|' +
    r'^<p>\s*Series of \w+(?<!English) collections\.?</p>$|' +
    r'.*reprints\.?</p>$',
    IGNORECASE)
headers = {'h2', 'h3', 'h4', 'h5', 'h6'}
lists = {'ul', 'ol'}
ROLE_MAPPING = {
    "cover": "cover_artist",
    "writer": "writer",
    "script": "writer",
    "plot": "writer",
    "story": "writer",
    "penciller": "penciller",
    "penciler": "penciller",
    "artist": "penciller",
    "breakdown": "penciller",
    "inker": "inker",
    "finisher": "inker",
    "colorist": "colorist",
    "colourist": "colorist",
    "letterer": "letterer",
    "editor": "editor"
}
# autopep8: on


def clean_description(description: str, short: bool = False) -> str:
    """Reduce the size of the volume/issue description (written in html) to only
    essential information. Removes images, lists (e.g. of authors), and fixes
    links that have a relative URL.

    Args:
        description (str): The description to clean.
        short (bool, optional): Only remove images and fix links.
            Defaults to False.

    Returns:
        str: The cleaned description.
    """
    if not description:
        return description

    soup = BeautifulSoup(description, 'html.parser')

    # Remove images
    for el in soup.find_all(["figure", "img"]):
        el.decompose()

    # Remove practically empty paragraphs
    for el in soup.find_all(["p"]):
        if not el.text.lstrip('.').strip():
            el.decompose()

    if not short:
        # Remove everything after the first title with list
        removed_elements = []
        for el in soup:
            if not isinstance(el, Tag):
                continue

            elif el.name is None:
                continue

            elif (
                removed_elements
                or el.name in headers
            ):
                removed_elements.append(el)

            elif el.name in lists:
                removed_elements.append(el)
                prev_sib = el.previous_sibling
                if (
                    prev_sib is not None
                    and prev_sib.text.endswith(':')
                ):
                    removed_elements.append(prev_sib)

            elif el.name == 'p':
                children = list(getattr(el, 'children', []))
                if (
                    1 <= len(children) <= 2
                    and children[0].name in ('b', 'i', 'strong')
                ):
                    removed_elements.append(el)

        for el in removed_elements:
            if isinstance(el, Tag):
                el.decompose()

    # Fix links
    for link in soup.find_all('a'):
        link: Tag
        link.attrs = {
            k: v
            for k, v in link.attrs.items()
            if not k.startswith('data-')
        }
        link['target'] = '_blank'
        href: str = first_of_range(link.attrs.get('href', ''))
        href = href.lstrip('.').lstrip('/')
        link['href'] = href
        if href and not href.startswith('http'):
            link['href'] = (
                Constants.CV_SITE_URL + '/' + href
            )

    result = str(soup)
    return result


class ComicVine:
    volume_field_list = ','.join((
        'aliases',
        'count_of_issues',
        'deck',
        'description',
        'id',
        'image',
        'issues',
        'name',
        'publisher',
        'site_detail_url',
        'start_year'
    ))
    issue_field_list = ','.join((
        'id',
        'issue_number',
        'name',
        'cover_date',
        'store_date',
        'description',
        'volume',
        'site_detail_url'
    ))
    extended_issue_field_list = ','.join((
        'person_credits',
        'character_credits',
        'team_credits',
        'location_credits',
        'story_arc_credits',
    ))
    search_field_list = ','.join((
        'aliases',
        'count_of_issues',
        'deck',
        'description',
        'id',
        'image',
        'name',
        'publisher',
        'site_detail_url',
        'start_year'
    ))

    def __init__(self, comicvine_api_key: Union[str, None] = None) -> None:
        """Start interacting with ComicVine.

        Args:
            comicvine_api_key (Union[str, None], optional): Instead of using the
                CV API key set in the settings, use the supplied one.
                Defaults to None.

        Raises:
            CredentialInvalid: No ComicVine API key is set in the settings
                and no key is given.
        """
        settings = Settings().get_settings()

        self.date_type = settings.date_type.value
        api_key = comicvine_api_key or settings.comicvine_api_key
        if not api_key:
            raise CredentialInvalid

        self.ssn = Session()
        self._params = {'format': 'json', 'api_key': api_key}
        self.ssn.params.update(self._params) # type: ignore
        return

    async def __call_api(
        self,
        session: AsyncSession,
        url_path: str,
        params: Dict[str, Any] = {}
    ) -> Dict[str, Any]:
        """Make an API call asynchronously (with error handling).

        Args:
            session (AsyncSession): The session to make the request with.

            url_path (str): The API endpoint to make the call to. E.g. '/volumes'.

            params (Dict[str, Any], optional): The URL parameters that should go
                with the request. The standard parameters (api_key and format)
                are already included.
                Defaults to {}.

        Raises:
            CredentialInvalid: The API key is not valid.
            MetadataSourceRateLimitReached: The rate limit is reached.
            MetadataSourceDataEntryNotFound: The ID doesn't map to any volume.
            MetadataSourceNotWorking: Something went wrong contacting CV.

        Returns:
            Dict[str, Any]: The raw API response.
        """
        url_path = force_suffix('/' + url_path.lstrip('/'), '/')

        try:
            response = await session.get(
                Constants.CV_API_URL + url_path,
                params={**self._params, **params}
            )

        except ClientError:
            raise MetadataSourceNotWorking(
                BrokenMetadataSourceReason.CONNECTION_ERROR
            )

        try:
            result: Dict[str, Any] = await response.json()

        except JSONDecodeError:
            if "API Key Blocked" in await response.text():
                raise MetadataSourceNotWorking(
                    BrokenMetadataSourceReason.ACCESS_DENIED
                )
            else:
                raise MetadataSourceNotWorking(
                    BrokenMetadataSourceReason.FAILED_PROCESSING_RESPONSE
                )

        if result['status_code'] == 100:
            raise CredentialInvalid

        elif result['status_code'] == 101:
            raise MetadataSourceDataEntryNotFound

        elif result['status_code'] == 107:
            raise MetadataSourceRateLimitReached

        return result

    def __determine_volume_number(self, volume_data: Dict[str, Any]) -> int:
        title = normalise_string(volume_data['name'] or '')

        volume_number = None
        volume_result = volume_regex.search(volume_data['deck'] or '')
        if volume_result:
            volume_number = force_range(extract_volume_number(
                volume_result.group(1)
            ))[0]

        if volume_number is None:
            prec_volume_result = preceding_volume_regex.search(
                volume_data['description'] or ''
            )
            if prec_volume_result and (
                not prec_volume_result.group(1)
                or normalise_string(prec_volume_result.group(1)) == title
            ):
                volume_number = force_range(extract_volume_number(
                    prec_volume_result.group(2)
                ))[0]
                if volume_number is not None:
                    volume_number += 1

        if volume_number is None:
            continuing_volume_result = continuing_volume_regex.search(
                volume_data['description'] or ''
            )
            if continuing_volume_result and (
                not continuing_volume_result.group(1)
                or normalise_string(continuing_volume_result.group(1)) == title
            ):
                volume_number = force_range(extract_volume_number(
                    continuing_volume_result.group(2)
                ))[0]
                if volume_number is not None:
                    volume_number -= 1

        if volume_number is None:
            volume_number = 1

        return volume_number

    def __format_volume_output(
        self,
        volume_data: Dict[str, Any]
    ) -> VolumeMetadata:
        """Format the API output containing the metadata of a volume.

        Args:
            volume_data (Dict[str, Any]): The API output.

        Returns:
            VolumeMetadata: The formatted data.
        """
        volume_number = self.__determine_volume_number(volume_data)

        description = clean_description(volume_data['description'])

        # Determine translation value
        translated = translation_regex.match(
            description or ''
        ) is not None

        result: VolumeMetadata = {
            'comicvine_id': int(volume_data['id']),
            'title': normalise_string(volume_data['name'] or ''),
            'year': normalise_year(volume_data.get('start_year', '')),
            'volume_number': volume_number,
            'cover_link': volume_data['image']['small_url'],
            'cover': None,
            'description': description,
            'site_url': volume_data['site_detail_url'],

            'aliases': [
                a.strip()
                for a in (volume_data.get('aliases') or '').split('\r\n')
                if a
            ],

            'publisher': (
                volume_data.get('publisher') or {}
            ).get('name'),

            'issue_count': int(volume_data['count_of_issues']),

            'translated': translated,
            'already_added': None, # Only used when searching
            'issues': None # Only used for certain fetches
        }

        return result

    def __format_issue_output(
        self,
        issue_data: Dict[str, Any]
    ) -> IssueMetadata:
        """Format the API output containing the metadata of the issue.

        Args:
            issue_data (Dict[str, Any]): The API output.

        Returns:
            IssueMetadata: The formatted data.
        """
        calculated_issue_number = force_range(extract_issue_number(
            issue_data['issue_number']
        ))[0]
        if calculated_issue_number is None:
            calculated_issue_number = 0.0

        result: IssueMetadata = {
            'comicvine_id': int(issue_data['id']),
            'volume_id': int(issue_data['volume']['id']),
            'issue_number': issue_data['issue_number'].replace('/', '-').strip(),
            'calculated_issue_number': calculated_issue_number,
            'title': normalise_string(issue_data['name'] or '') or None,
            'date': issue_data[self.date_type] or None,
            'description': clean_description(
                issue_data['description'],
                short=True
            ),
            'site_url': issue_data['site_detail_url'] or None,
            'volume_title': issue_data['volume']['name'],
            'volume_site_url': issue_data['volume']['site_detail_url']
        }

        return result

    def __format_extended_metadata_output(
        self,
        metadata_output: Dict[str, Any]
    ) -> ExtendedIssueFileMetadata:
        """Format the API output containing the extended metadata of an issue.

        Args:
            metadata_output (Dict[str, Any]): The API output.

        Returns:
            ExtendedIssueFileMetadata: The formatted data.
        """
        def names(key): return list(
            map(lambda i: i["name"], metadata_output[key]))

        result: ExtendedIssueFileMetadata = {
            'cover_artist': [],
            'writer': [],
            'penciller': [],
            'inker': [],
            'colorist': [],
            'letterer': [],
            'editor': [],
            'characters': names('character_credits'),
            'teams': names('team_credits'),
            'locations': names('location_credits'),
            'storyarc': names('story_arc_credits')
        }

        for person in metadata_output["person_credits"]:
            roles = person["role"].replace(", ", ",").split(",")
            for role in roles:
                if role in ROLE_MAPPING:
                    result[ROLE_MAPPING[role]].append(person["name"])

        return result

    def __format_search_output(
        self,
        search_results: List[Dict[str, Any]]
    ) -> List[VolumeMetadata]:
        """Format the API output containing volume search results.

        Args:
            search_results (List[Dict[str, Any]]): The API output.

        Returns:
            List[VolumeMetadata]: The formatted data.
        """
        cursor = get_db()

        formatted_results = [
            self.__format_volume_output(r)
            for r in search_results
        ]

        # Mark entries that are already added
        volume_ids: Dict[int, int] = dict(cursor.execute(f"""
            SELECT comicvine_id, id
            FROM volumes
            WHERE comicvine_id IN ({','.join('?' for _ in formatted_results)})
            LIMIT 50;
            """,
            tuple(r["comicvine_id"] for r in formatted_results)
        ))

        for r in formatted_results:
            r['already_added'] = volume_ids.get(r["comicvine_id"])

        LOGGER.debug(
            'Searching for volumes with query result: %s',
            formatted_results
        )
        return formatted_results

    async def __sleep_iter(
        self,
        iterable: Iterable[T],
        batch_size: int
    ) -> AsyncGenerator[T, None]:
        """Iterate over the given iterable, but sleep in between. The duration
        is based on how large the batch is that each iteration is yielded. Acts
        as a cooldown between batches of requests to the API.

        Args:
            iterable (Iterable[T]): The batches to iterate over and yield.
            batch_size (int): The size of each batch.

        Yields:
            AsyncGenerator[T, None]: The batch, with a sleep done before if
                required.
        """
        batch_brake_time = Constants.CV_BRAKE_TIME * batch_size
        for index, batch in enumerate(iterable):
            if index:
                LOGGER.debug(
                    "Waiting %ss to keep the CV rate limit happy",
                    batch_brake_time
                )
                await sleep(batch_brake_time)

            yield batch
        return

    def test_key(self) -> None:
        """Test if the API key works.

        Raises:
            CredentialInvalid: The API key is not valid.
            MetadataSourceNotWorking: Something went wrong contacting CV.
        """
        async def _test_key():
            async with AsyncSession() as session:
                # Simply make a call to any endpoint to check. This endpoint
                # isn't used by Kapowarr so by using it now we don't
                # unnecessarily get closer to the rate limit of
                # important endpoints.
                await self.__call_api(
                    session,
                    '/publisher/4010-31',
                    {'field_list': 'id'}
                )

        return run(_test_key())

    async def fetch_volume(self, cv_id: Union[str, int]) -> VolumeMetadata:
        """Get the metadata of a volume, including its issues.

        Args:
            cv_id (Union[str, int]): The CV ID of the volume.

        Raises:
            CredentialInvalid: The API key is not valid.
            MetadataSourceRateLimitReached: The rate limit is reached.
            MetadataSourceDataEntryNotFound: Couldn't convert string CV ID to
                number.
            MetadataSourceDataEntryNotFound: The ID doesn't map to any volume.
            MetadataSourceNotWorking: Something went wrong contacting CV.

        Returns:
            VolumeMetadata: The metadata of the volume, including issues.
        """
        try:
            cv_id = to_full_string_cv_id((cv_id,))[0]
        except ValueError:
            raise MetadataSourceDataEntryNotFound

        LOGGER.debug(f'Fetching volume data for {cv_id}')

        try:
            async with AsyncSession() as session:
                result = await self.__call_api(
                    session,
                    f'/volume/{cv_id}',
                    {'field_list': self.volume_field_list}
                )
                StatusHandlers().clear(StatusType.CV_RATE_LIMIT, "fetch_volume")

                volume_info = self.__format_volume_output(result['results'])
                volume_info['issues'] = await self.fetch_issues((cv_id,))

                LOGGER.debug('Fetching volume data result: %s', volume_info)

                volume_info['cover'] = await session.get_content(
                    volume_info['cover_link'],
                    quiet_fail=True
                ) or None

                return volume_info

        except MetadataSourceRateLimitReached:
            StatusHandlers().report(StatusType.CV_RATE_LIMIT, "fetch_volume")
            raise

    async def fetch_volumes(
        self,
        cv_ids: Sequence[Union[str, int]]
    ) -> List[VolumeMetadata]:
        """Get the metadata of the volumes, without their issues.

        Args:
            cv_ids (Sequence[Union[str, int]]): The CV IDs of the volumes.

        Raises:
            CredentialInvalid: The API key is not valid.
            MetadataSourceDataEntryNotFound: Couldn't convert string CV ID to
                number.
            MetadataSourceNotWorking: Something went wrong contacting CV.

        Returns:
            List[VolumeMetadata]: The metadata of the volumes, without issues.
                The list of volumes could be incomplete if the rate limit was
                reached or if an ID couldn't be found.
        """
        try:
            formatted_cv_ids = to_string_cv_id(cv_ids)
        except ValueError:
            raise MetadataSourceDataEntryNotFound

        LOGGER.debug(f'Fetching volume data for {formatted_cv_ids}')

        # Each request to CV can return 100 volumes. Make 10 requests at the
        # same time (one batch). Wait/cooldown in between batches. Spending time
        # fetching covers immediately after each batch increases cooldown.
        volume_infos = []
        rate_limit_reached = False
        async with AsyncSession() as session:
            async for request_batch in self.__sleep_iter(
                batched(formatted_cv_ids, 1000), 10
            ):
                tasks = (
                    self.__call_api(
                        session,
                        '/volumes',
                        {
                            'field_list': self.volume_field_list,
                            'filter': f'id:{"|".join(id_batch)}'
                        }
                    )
                    for id_batch in batched(request_batch, 100)
                )
                responses = await gather(*tasks, return_exceptions=True)

                # Format volume responses and prep cover requests
                batch_volumes: List[VolumeMetadata] = []
                for batch in responses:
                    if isinstance(batch, MetadataSourceRateLimitReached):
                        rate_limit_reached = True
                        continue

                    if isinstance(batch, BaseException):
                        raise batch

                    batch_volumes.extend(
                        map(self.__format_volume_output, batch["results"])
                    )

                cover_map: Dict[int, Any] = {
                    volume['comicvine_id']: session.get_content(
                        volume['cover_link'],
                        quiet_fail=True
                    )
                    for volume in batch_volumes
                }

                # Fetch covers and add them to the volume info
                cover_responses = dict(zip(
                    cover_map.keys(),
                    await gather(*cover_map.values())
                ))
                for volume in batch_volumes:
                    volume['cover'] = cover_responses.get(
                        volume['comicvine_id']
                    ) or None

                volume_infos.extend(batch_volumes)

                if rate_limit_reached:
                    break

        if rate_limit_reached:
            StatusHandlers().report(
                StatusType.CV_RATE_LIMIT, "fetch_volume"
            )
        else:
            StatusHandlers().clear(
                StatusType.CV_RATE_LIMIT, "fetch_volume"
            )

        return volume_infos

    async def fetch_issues(
        self,
        cv_ids: Sequence[Union[str, int]],
        issue_ids_supplied: bool = False
    ) -> List[IssueMetadata]:
        """Get the metadata of the issues of volumes.

        Args:
            cv_ids (Sequence[Union[str, int]]): The CV IDs of the volumes.
            issue_ids_supplied (bool, optional): Whether the CV IDs are not of
                the volumes, but instead actually of specific issues.
                Defaults to False.

        Raises:
            CredentialInvalid: The API key is not valid.
            MetadataSourceDataEntryNotFound: Couldn't convert string CV ID to
                number.
            MetadataSourceNotWorking: Something went wrong contacting CV.

        Returns:
            List[IssueMetadata]: The metadata of all the issues inside the
                volumes. The list of issues could be incomplete if the rate
                limit was reached or if an ID couldn't be found.
        """
        try:
            formatted_cv_ids = to_string_cv_id(cv_ids)
        except ValueError:
            raise MetadataSourceDataEntryNotFound

        LOGGER.debug(f'Fetching issue data for volumes {formatted_cv_ids}')

        if not issue_ids_supplied:
            filter_string = "volume:%s"
        else:
            filter_string = "id:%s"

        issue_infos = []
        rate_limit_reached = False
        async with AsyncSession() as session:
            for id_batch in batched(formatted_cv_ids, 50):
                batch_filter = "|".join(id_batch)
                try:
                    results = await self.__call_api(
                        session,
                        '/issues',
                        {
                            'field_list': self.issue_field_list,
                            'filter': filter_string % batch_filter
                        }
                    )

                except MetadataSourceRateLimitReached:
                    rate_limit_reached = True
                    break

                issue_infos.extend((
                    self.__format_issue_output(r)
                    for r in results['results']
                ))

                if results['number_of_total_results'] <= 100:
                    continue

                async for offset_batch in self.__sleep_iter(batched(
                    range(100, results['number_of_total_results'], 100), 10
                ), 10):
                    tasks = (
                        self.__call_api(
                            session,
                            '/issues',
                            {
                                'field_list': self.issue_field_list,
                                'filter': filter_string % batch_filter,
                                'offset': offset
                            }
                        )
                        for offset in offset_batch
                    )
                    responses = await gather(*tasks, return_exceptions=True)

                    for batch in responses:
                        if isinstance(batch, MetadataSourceRateLimitReached):
                            rate_limit_reached = True
                            continue

                        if isinstance(batch, BaseException):
                            raise batch

                        issue_infos.extend((
                            self.__format_issue_output(r)
                            for r in batch['results']
                        ))

                    if rate_limit_reached:
                        break

                if rate_limit_reached:
                    break

        if rate_limit_reached:
            StatusHandlers().report(
                StatusType.CV_RATE_LIMIT, "fetch_issues"
            )
        else:
            StatusHandlers().clear(
                StatusType.CV_RATE_LIMIT, "fetch_issues"
            )

        return issue_infos

    async def fetch_extended_metadata_issues(
        self,
        cv_ids: Sequence[int]
    ) -> Dict[int, ExtendedIssueFileMetadata]:
        """Get the extended metadata of multiple issues.

        Args:
            cv_ids (Sequence[Union[str, int]]): The CV IDs of the issues.

        Raises:
            MetadataSourceDataEntryNotFound: The ID doesn't map to any issue.

        Returns:
            Union[int, ExtendedIssueMetadata]: The CV ID of the issue mapped
                to its data. The collection of issues could be incomplete if the
                rate limit was reached.
        """
        LOGGER.debug(f'Fetching extended issue metadata for issue {cv_ids}')

        issue_infos: Dict[int, ExtendedIssueFileMetadata] = {}
        rate_limit_reached = False
        async with AsyncSession() as session:
            async for id_batch in self.__sleep_iter(batched(cv_ids, 10), 10):
                tasks = (
                    self.__call_api(
                        session,
                        f'/issue/4000-{cv_id}',
                        {'field_list': self.extended_issue_field_list}
                    )
                    for cv_id in id_batch
                )
                responses = await gather(*tasks, return_exceptions=True)

                for cv_id, response in zip(id_batch, responses):
                    if isinstance(response, MetadataSourceRateLimitReached):
                        rate_limit_reached = True
                        continue
                    if isinstance(response, BaseException):
                        raise response

                    issue_infos[cv_id] = self.__format_extended_metadata_output(
                        response["results"]
                    )

                if rate_limit_reached:
                    break

        if rate_limit_reached:
            StatusHandlers().report(
                StatusType.CV_RATE_LIMIT, "fetch_issue"
            )
        else:
            StatusHandlers().clear(
                StatusType.CV_RATE_LIMIT, "fetch_issue"
            )

        return issue_infos

    async def __search_volume(
        self, query: str
    ) -> List[Dict[str, Any]]:
        try:
            query = to_full_string_cv_id((query,))[0]

        except ValueError:
            return []

        async with AsyncSession() as session:
            result = await self.__call_api(
                session,
                f'/volume/{query}',
                {'field_list': self.search_field_list}
            )
            return [result['results']]

    async def __search_query(
        self, query: str
    ) -> List[Dict[str, Any]]:
        async with AsyncSession() as session:
            results = await self.__call_api(
                session,
                '/search',
                {
                    'query': query,
                    'resources': 'volume',
                    'limit': 50,
                    'field_list': self.search_field_list
                }
            )
            return results['results']

    async def search_volumes(
        self,
        query: str,
        allow_rate_limit_reached: bool = False
    ) -> List[VolumeMetadata]:
        """Search for volumes.

        Args:
            query (str): The query to use when searching.
            allow_rate_limit_reached (bool, optional): Instead of a
                MetadataSourceRateLimitReached exception being thrown, return an
                empty list.
                Defaults to False.

        Raises:
            MetadataSourceRateLimitReached: The rate limit is reached, and
                `allow_rate_limit_reached` is `False`.
            CredentialInvalid: The API key is not valid.
            MetadataSourceNotWorking: Something went wrong contacting CV.

        Returns:
            List[VolumeMetadata]: The search results.
        """
        LOGGER.debug(f'Searching for volumes with the query {query}')

        try:
            if query.startswith(('4050-', 'cv:')):
                results = await self.__search_volume(query)
            else:
                results = await self.__search_query(query)
            StatusHandlers().clear(StatusType.CV_RATE_LIMIT, "search_volumes")

        except MetadataSourceDataEntryNotFound:
            return []

        except MetadataSourceRateLimitReached:
            StatusHandlers().report(StatusType.CV_RATE_LIMIT, "search_volumes")
            if allow_rate_limit_reached:
                return []
            raise

        if not results:
            return []

        return self.__format_search_output(results)

    async def filenames_to_cvs(
        self,
        file_groups: Dict[int, Dict[str, FilenameData]],
        only_english: bool
    ) -> Dict[int, LibraryImportMatch]:
        """Match groups of filenames to CV volumes.

        Args:
            file_groups (Dict[int, Dict[str, FilenameData]]): The file groups.
                Is a mapping from group number to a mapping of filename to
                filename data for all files in that group.
            only_english (bool): Only match to english volumes.

        Raises:
            CredentialInvalid: The API key is not valid.
            MetadataSourceNotWorking: Something went wrong contacting CV.

        Returns:
            Dict[int, LibraryImportMatch]: A mapping from the group number to
                its match at CV.
        """
        # All files in a group share a series title. Searching is done by series
        # title, so search for every title/group instead of for every file.
        titles_to_groups: Dict[str, List[int]] = {}
        for group_numbers, file_group in file_groups.items():
            series_name = next(iter(file_group.values()))['series'].lower()
            titles_to_groups.setdefault(series_name, []).append(group_numbers)

        # Search for each title in batches
        titles_to_results: Dict[str, List[VolumeMetadata]] = {}
        async for title_batch in self.__sleep_iter(
            batched(list(titles_to_groups), 10), 10
        ):
            titles_to_results.update(dict(zip(
                title_batch,
                await gather(*(
                    self.search_volumes(title, allow_rate_limit_reached=True)
                    for title in title_batch
                ))
            )))

        matches: Dict[int, LibraryImportMatch] = {}
        for title, group_numbers in titles_to_groups.items():
            for group_number in group_numbers:
                result = select_best_volume_result_for_file(
                    file_groups[group_number],
                    titles_to_results[title],
                    only_english=only_english
                )

                if result is None:
                    matches[group_number] = {
                        'id': None,
                        'title': None,
                        'issue_count': None,
                        'link': None
                    }

                else:
                    matches[group_number] = {
                        'id': result['comicvine_id'],
                        'title': f"{result['title']} ({result['year']})",
                        'issue_count': result['issue_count'],
                        'link': result['site_url']
                    }

        return matches
