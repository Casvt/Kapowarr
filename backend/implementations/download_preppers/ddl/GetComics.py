# -*- coding: utf-8 -*-

from asyncio import gather, run
from functools import reduce
from hashlib import sha1
from re import IGNORECASE, compile
from typing import Callable, List, Tuple, Union
from urllib.parse import urlparse

from aiohttp import ClientError
from bencoding import bencode
from bs4 import BeautifulSoup, Tag
from requests import RequestException

from backend.base.custom_exceptions import (DownloadLinkBroken,
                                            DownloadLinkRejected,
                                            DownloadServiceRateLimitReached,
                                            EnqueuingDownloadFailure,
                                            IssueNotFound)
from backend.base.definitions import (GC_DOWNLOAD_SERVICE_TERMS,
                                      BlocklistReason, Download,
                                      DownloadClientIdentifier, DownloadGroup,
                                      DownloadLinkRejectedReason,
                                      DownloadPrepper, DownloadService,
                                      DownloadType,
                                      EnqueuingDownloadFailureReason,
                                      GCDownloadService, SpecialVersion)
from backend.base.file_extraction import (extract_filename_data,
                                          refine_special_version)
from backend.base.helpers import (AsyncSession, Session, build_magnet_link,
                                  check_overlapping_issues, first_of_range,
                                  fix_year, force_range, get_torrent_info,
                                  normalize_size, normalize_year)
from backend.base.logging import LOGGER
from backend.implementations.blocklist import (add_to_blocklist,
                                               blocklist_contains)
from backend.implementations.download_client_manager import DownloadClients
from backend.implementations.download_prepper_manager import DownloadPreppers
from backend.implementations.external_client_manager import ExternalClients
from backend.implementations.flaresolverr import FlareSolverr
from backend.implementations.indexer_client_manager import IndexerClients
from backend.implementations.matching import download_group_filter
from backend.implementations.volumes import Volume
from backend.internals.db import iter_commit

mediafire_dd_regex = compile(
    r'https?://download\d+\.mediafire\.com/',
    IGNORECASE
)
size_regex = compile(
    r'\d+(?:\.\d+)?\s*(?:B|Ki?B|Mi?B|Gi?B|Ti?B)',
    IGNORECASE
)


# region Scraping
def _get_title(
    soup: BeautifulSoup
) -> Union[str, None]:
    """From a GC article, extract the title of the article.

    Args:
        soup (BeautifulSoup): The soup of the GC article.

    Returns:
        Union[str, None]: The title of the article, or `None` if not found.
    """
    title_el = soup.find("h1")
    if not title_el:
        return None
    return title_el.text


def _check_download_link(
    link_text: str,
    link: str,
    torrent_client_available: bool
) -> Union[GCDownloadService, None]:
    """Check if download link is supported and allowed.

    Args:
        link_text (str): The title of the link.
        link (str): The link itself.
        torrent_client_available (bool): Whether a torrent client is available.

    Returns:
        Union[GCDownloadService, None]: Either the GC service that the button
        is for or `None` if it's not allowed/unknown.
    """
    LOGGER.debug(f'Checking download link: {link}, {link_text}')
    if not link:
        return

    if not link.startswith(('http', 'magnet:?')):
        return

    # Check if link is in blocklist
    if blocklist_contains(link):
        return

    # Check if link is from a service that should be avoided
    if link.startswith(('https://sh.st/', 'https://torrentgalaxy.to/')):
        return

    # Check if link is from supported service
    for service, versions in GC_DOWNLOAD_SERVICE_TERMS.items():
        if any(s in link_text for s in versions):
            LOGGER.debug(
                f'Checking download link: {link_text} maps to {service.value}'
            )

            if 'torrent' in service.value and not torrent_client_available:
                return

            return service

    return


_link_filter_1: Callable[[Tag], bool] = lambda e: (
    e.name == 'p'
    and 'Language' in e.text
    and e.find('p') is None
)


def _extract_button_links(
    body: Tag,
    torrent_client_available: bool
) -> List[DownloadGroup]:
    """Extract download groups that are a list of big buttons.

    Args:
        body (Tag): The body to extract from.
        torrent_client_available (bool): Whether a client is available.

    Returns:
        List[DownloadGroup]: The download groups.
    """
    download_groups: List[DownloadGroup] = []
    for group in body.find_all(_link_filter_1):
        group: Tag
        if not group.next_sibling:
            continue

        # Process data about group
        extracted_title = group.get_text('\x00')
        title = extracted_title.partition('\x00')[0]
        processed_title = extract_filename_data(
            title,
            assume_volume_number=False,
            fix_year=True
        )

        if processed_title['special_version'] == 'cover':
            continue

        if (
            processed_title["year"] is None
            and "Year :\x00\xa0" in extracted_title
        ):
            year = normalize_year(
                extracted_title
                .split("Year :\x00\xa0")[1]
                .split(" |")[0]
                .split('-')[0]
            )
            if year:
                processed_title["year"] = fix_year(year)

        size = 0
        if "Size :\x00" in extracted_title:
            size = normalize_size(
                extracted_title
                .split("Size :\x00")[1]
                .strip()
            )

        result: DownloadGroup = {
            "web_sub_title": title,
            "size": size,
            "info": processed_title,
            "links": {}
        }

        # Extract links from group
        first_find = True
        for e in group.next_sibling.next_elements: # type: ignore
            e: Tag
            if e.name == 'hr':
                break

            elif (
                e.name == 'div'
                and 'aio-button-center' in (e.attrs.get('class', []))
            ):
                group_link: Union[Tag, None] = e.find('a') # type: ignore
                if not group_link:
                    continue
                link_title = group_link.text.strip().lower()
                if group_link.get('href') is None:
                    continue
                href: str = first_of_range(group_link.get('href') or '')
                if not href:
                    continue

                match = _check_download_link(
                    link_title,
                    href,
                    torrent_client_available
                )
                if match:
                    if first_find:
                        download_groups.append(result)
                        first_find = False

                    result['links'].setdefault(match, []).append(href)

    return download_groups


_link_filter_2: Callable[[Tag], bool] = lambda e: (
    e.name == 'li'
    and e.parent is not None
    and e.parent.name == 'ul'
    and e.find('a') is not None
)


def _extract_list_links(
    body: Tag,
    torrent_client_available: bool
) -> List[DownloadGroup]:
    """Extract download groups that are in an unsorted list.

    Args:
        body (Tag): The body to extract from.
        torrent_client_available (bool): Whether a client is available.

    Returns:
        List[DownloadGroup]: The download groups.
    """
    download_groups: List[DownloadGroup] = []
    for group in body.find_all(_link_filter_2):
        # Process data about group
        title: str = group.get_text('\x00').partition('\x00')[0]
        processed_title = extract_filename_data(
            title,
            assume_volume_number=False,
            fix_year=True
        )

        if processed_title['special_version'] == 'cover':
            continue

        size = 0
        size_result = size_regex.search(title)
        if size_result:
            size = normalize_size(size_result.group(0))

        result: DownloadGroup = {
            "web_sub_title": title,
            "size": size,
            "info": processed_title,
            "links": {}
        }

        # Extract links from group
        first_find = True
        for group_link in group.find_all('a'):
            group_link: Tag
            if group_link.get('href') is None:
                continue
            link_title = group_link.text.strip().lower()
            href: str = first_of_range(group_link.get('href') or '')
            if not href:
                continue

            match = _check_download_link(
                link_title,
                href,
                torrent_client_available
            )
            if match:
                if first_find:
                    download_groups.append(result)
                    first_find = False

                result['links'].setdefault(match, []).append(href)

    return download_groups


# region Group Handling
def _sort_link_paths(p: List[DownloadGroup]) -> Tuple[float, int]:
    """Sort the link paths. SV's are sorted highest, then from largest range to
    least, then from least downloads to most for equal range.

    Args:
        p (List[DownloadGroup]): A link path.

    Returns:
        Tuple[float, int]: The rating (lower is better).
    """
    if not p:
        return (float('inf'), 1)

    if p[0]['info']['special_version']:
        return (0.0, 0)

    issues_covered = sum(
        reduce(
            lambda a, b: (b - a) or 1,
            force_range(entry["info"]["issue_number"])
        )
        for entry in p
        if entry["info"]["issue_number"] is not None
    )

    if not issues_covered:
        # No entries have issue numbers
        return (float('inf'), 1)

    return (1 / issues_covered, len(p))


def _rate_limited_service(
    download_service: GCDownloadService,
    url: str
) -> DownloadService:
    """Determine the service that is actually rate limiting, which doesn't have
    to be equal to what service will be downloaded from. E.g. GetComics has
    redirect links to other services, so if GetComics rate limits, then GC is
    the limiting service, not the service that the link will redirect to.

    Args:
        download_service (GCDownloadService): The download service that the link
            will lead to.
        url (str): The link as it was when the response that it was rate limited
            was received.

    Returns:
        DownloadService: What service is actually rate limiting.
    """
    host = urlparse(url).hostname or ""
    if host == "getcomics.org" or host.endswith(".getcomics.org"):
        return DownloadService.GETCOMICS

    try:
        return DownloadService(download_service.value)
    except ValueError:
        return DownloadService.GETCOMICS


async def _purify_link(
    download_service: GCDownloadService,
    link: str
) -> Tuple[str, DownloadClientIdentifier]:
    """Extract the link that directly leads to the download from the link
    in the GC article.

    Args:
        download_service (GCDownloadService): The service that the link is of.
        link (str): The link in the GC article.

    Raises:
        DownloadLinkBroken: Link is invalid, not supported or broken.
        DownloadServiceRateLimitReached: We're rate limited by the service.
        ClientError: Failed to fetch link.

    Returns:
        Tuple[str, DownloadClientIdentifier]: The pure link, and the identifier
            of the download class for the service.
    """
    LOGGER.debug(f'Purifying link: {link}')
    if (
        download_service == GCDownloadService.GETCOMICS_TORRENT
        and link.startswith("magnet:?")
    ):
        # Direct magnet link
        return link, DownloadClientIdentifier.TORRENT

    async with AsyncSession(root_url_to_fs=True) as session:
        r = await session.get(link)

    url = str(r.real_url)

    if r.status == 429:
        raise DownloadServiceRateLimitReached(
            _rate_limited_service(download_service, str(r.real_url))
        )

    if FlareSolverr.is_cf_challenge(r.status, r.headers):
        raise DownloadLinkRejected(
            DownloadLinkRejectedReason.TEMPORARILY_UNAVAILABLE
        )

    if not r.ok:
        raise DownloadLinkBroken(link)

    content_type = r.headers.getone("Content-Type", "")

    if download_service == GCDownloadService.MEGA:
        if "#F!" in url or "/folder/" in url:
            # Folder download
            return url, DownloadClientIdentifier.MEGA_FOLDER

        # Normal file download
        return url, DownloadClientIdentifier.MEGA

    elif download_service == GCDownloadService.MEDIAFIRE:
        if 'error.php' in url:
            # Link is broken
            raise DownloadLinkBroken(link)

        elif '/folder/' in url:
            # Folder download
            return url, DownloadClientIdentifier.MEDIAFIRE

        elif mediafire_dd_regex.search(url):
            # Link on page was to pure link
            return url, DownloadClientIdentifier.DDL

        # Normal file download
        return url, DownloadClientIdentifier.MEDIAFIRE

    elif download_service == GCDownloadService.WETRANSFER:
        return url, DownloadClientIdentifier.WETRANSFER

    elif download_service == GCDownloadService.PIXELDRAIN:
        if '/l/' in url:
            # Folder download
            return url, DownloadClientIdentifier.PIXELDRAIN_FOLDER

        # File download
        return url, DownloadClientIdentifier.PIXELDRAIN

    elif (
        download_service == GCDownloadService.GETCOMICS_TORRENT
        and content_type == "application/x-bittorrent"
    ):
        # Link is to torrent file
        info = get_torrent_info(await r.read())
        name = info[b"name"]
        hash = sha1(bencode(info)).hexdigest()

        return build_magnet_link(hash, name), DownloadClientIdentifier.TORRENT

    else:
        # Link is DDL download from getcomics
        # ('Main Server', 'Mirror Server', 'Link 1', 'Link 2', etc.)
        return url, DownloadClientIdentifier.DDL


# region Prepper
@DownloadPreppers.register_prepper(DownloadType.DDL, "GetComics")
class GetComicsPrepper(DownloadPrepper):
    @property
    def web_title(self) -> Union[str, None]:
        return self._web_title

    def __init__(
        self,
        link: str,
        indexer_id: int,
        title: str,
        volume_id: int,
        issue_id: Union[int, None] = None,
        web_link: Union[str, None] = None,
        force_match: bool = False
    ) -> None:
        self.link = link
        self.web_link = web_link or link
        self.indexer_id = indexer_id
        self.volume_id = volume_id
        self.issue_id = issue_id
        self.force_match = force_match
        self.title = title
        self.title_data = extract_filename_data(
            title,
            assume_volume_number=False,
            fix_year=True
        )

        self._web_title = None
        return

    def __fetch_page(self) -> BeautifulSoup:
        LOGGER.debug(f"Extracting download links from {self.link}")

        with Session() as session:
            try:
                response = session.get(self.link)

                if response.status_code == 429:
                    raise EnqueuingDownloadFailure(
                        EnqueuingDownloadFailureReason.LINK_RATE_LIMITED
                    )

                if not response.ok:
                    raise RequestException

                return BeautifulSoup(response.text, 'html.parser')

            except RequestException:
                raise EnqueuingDownloadFailure(
                    EnqueuingDownloadFailureReason.WEBPAGE_BROKEN
                )

    def __get_download_groups(self, soup: BeautifulSoup) -> List[DownloadGroup]:
        """From a GC article, extract the download groups.

        Args:
            soup (BeautifulSoup): The soup of the GC article.

        Returns:
            List[DownloadGroup]: The download groups.
        """
        LOGGER.debug('Extracting download groups')

        torrent_client_available = bool(
            ExternalClients.clients[DownloadType.TORRENT]
        )

        body: Union[Tag, None] = soup.find(
            'section', {'class': 'post-contents'}
        ) # type: ignore
        if not body:
            return []

        download_groups = _extract_button_links(
            body, torrent_client_available
        )
        download_groups.extend(
            _extract_list_links(body, torrent_client_available)
        )

        indexer_data = IndexerClients.get_client(
            self.indexer_id
        ).get_indexer_data()
        service_preference = indexer_data['gc_service_preference'] or []

        avoid_gc_preference = service_preference.copy()
        avoid_gc_preference.remove(GCDownloadService.GETCOMICS)
        avoid_gc_preference.append(GCDownloadService.GETCOMICS)

        for group in download_groups:
            group["links"] = {
                k: v
                for k, v in sorted(
                    group["links"].items(),
                    key=lambda k: (
                        avoid_gc_preference.index(k[0].value)

                        if indexer_data["gc_avoid_large_downloads"]
                        and group['size'] >= 400000000
                        else

                        service_preference.index(k[0].value)
                    )
                )
            }

        LOGGER.debug(f'Download groups: {download_groups}')
        return download_groups

    def __create_link_paths(
        self,
        download_groups: List[DownloadGroup]
    ) -> List[List[DownloadGroup]]:
        """
        Based on the download groups, find different "paths" to download
        the most amount of content without overlapping. E.g. on the same page, there
        might be a download for `TPB + Extra's`, `TPB`, `Issue A-B` and for
        `Issue C-D`. A path would be created for `TPB + Extra's`. A second path
        would be created for `TPB` and a third path for `Issue A-B` + `Issue C-D`.
        Paths 2 and on are basically backup options for if path 1 doesn't work, to
        still get the most content out of the page.

        Args:
            download_groups (List[DownloadGroup]): The download groups.

        Returns:
            List[List[DownloadGroup]]: The list contains all paths. Each path is
                a list of download groups that don't overlap.
        """
        LOGGER.debug('Creating link paths')

        # Get info of volume
        volume = Volume(self.volume_id)
        volume_data = volume.get_data()
        ending_year = volume.get_ending_year()
        volume_issues = volume.get_issues()

        link_paths: List[List[DownloadGroup]] = []
        if self.force_match:
            link_paths.append([])

        for group in download_groups:
            if not (self.force_match or download_group_filter(
                group['info'],
                volume_data,
                ending_year,
                volume_issues
            )):
                continue

            # Group matches/contains what is desired to be downloaded
            group["info"] = refine_special_version(volume_data, group["info"])

            if self.force_match:
                # Add all to the same group
                link_paths[0].append(group)

            elif group["info"]['special_version'] != SpecialVersion.NORMAL:
                link_paths.append([group])

            else:
                # Find path with ranges and single issues that doesn't have
                # a link that already covers this one
                for path in link_paths:
                    for entry in path:
                        if entry["info"]["special_version"] != SpecialVersion.NORMAL:
                            break

                        elif check_overlapping_issues(
                            entry["info"]["issue_number"], # type: ignore
                            group["info"]["issue_number"] # type: ignore
                        ):
                            break

                    else:
                        # No conflicts found so add to path
                        path.append(group)
                        break
                else:
                    # Conflict in all paths found so start a new one
                    link_paths.append([group])

        link_paths.sort(key=_sort_link_paths)

        LOGGER.debug(f'Link paths: {link_paths}')
        return link_paths

    async def __purify_download_group(
        self,
        group: DownloadGroup,
        links: List[Tuple[GCDownloadService, str]],
        start_index: int
    ) -> Tuple[
        Union[Tuple[GCDownloadService, str, DownloadClientIdentifier], None],
        int,
        bool
    ]:
        """Find the next usable link in a download group.

        Args:
            group (DownloadGroup): The download group to convert.
            links (List[Tuple[GCDownloadService, str]]): The group's links.
            start_index (int): The first link to try.

        Returns:
            Tuple[Union[Tuple[GCDownloadService, str, DownloadClientIdentifier], None], int, bool]:
                If successful: the service, purified link, client identifier,
                next link index and whether a link was skipped because it was
                temporarily unavailable. If not: `None`, the index after the
                last link and again the bool for an temporarily unavailable link.
        """
        unavailable = False
        for index in range(start_index, len(links)):
            service, link = links[index]
            try:
                pure_link, identifier = await _purify_link(service, link)

            except DownloadLinkBroken:
                # Link broken
                add_to_blocklist(
                    web_link=self.web_link,
                    web_title=self._web_title,
                    web_sub_title=group['web_sub_title'],
                    download_link=link,
                    download_service=service,
                    volume_id=self.volume_id,
                    issue_id=self.issue_id,
                    reason=BlocklistReason.LINK_BROKEN
                )
                continue

            except (
                ClientError, DownloadLinkRejected,
                DownloadServiceRateLimitReached
            ):
                # Link blocked by CF and FS not setup,
                # or Link blocked by CF but FS couldn't solve it,
                # or Link is rate limited so just go to the next one
                unavailable = True
                continue

            return (service, pure_link, identifier), index + 1, unavailable

        return None, len(links), unavailable

    async def __purify_download_groups(
        self,
        pending: List[
            Tuple[DownloadGroup, List[Tuple[GCDownloadService, str]], int]
        ]
    ) -> List[Tuple[
        Union[Tuple[GCDownloadService, str, DownloadClientIdentifier], None],
        int,
        bool
    ]]:
        return list(await gather(*(
            self.__purify_download_group(group, links, start_index)
            for group, links, start_index in pending
        )))

    def __create_download(
        self,
        group: DownloadGroup,
        candidate: Tuple[GCDownloadService, str, DownloadClientIdentifier]
    ) -> Tuple[Union[Download, None], bool, bool]:
        """Create a download outside the event loop used to resolve its link.

        Returns:
            Tuple[Union[Download, None], bool, bool]: The download, whether to
                try another link, and whether a service rate limit was reached.
        """
        service, pure_link, identifier = candidate
        try:
            dl_instance = DownloadClients.get_client(identifier)(
                download_link=pure_link,
                volume_id=self.volume_id,
                covered_issues=group["info"]["issue_number"],
                download_service=service, # type: ignore
                source_name=service.value,
                web_link=self.web_link,
                web_title=self._web_title,
                web_sub_title=group['web_sub_title'],
                forced_match=self.force_match
            )

        except DownloadLinkRejected as e:
            if e.reason == DownloadLinkRejectedReason.TEMPORARILY_UNAVAILABLE:
                return None, True, True
            else:
                return None, True, False

        except DownloadLinkBroken:
            # Link broken
            add_to_blocklist(
                web_link=self.web_link,
                web_title=self._web_title,
                web_sub_title=group['web_sub_title'],
                download_link=pure_link,
                download_service=service,
                volume_id=self.volume_id,
                issue_id=self.issue_id,
                reason=BlocklistReason.LINK_BROKEN
            )
            return None, True, False

        except IssueNotFound:
            # The group refers to issues that don't exist in the
            # volume, and download is not forced.
            return None, False, False

        except DownloadServiceRateLimitReached:
            # Link works but the download limit for the service is reached.
            return None, True, True

        return dl_instance, False, False

    def __test_paths(
        self,
        link_paths: List[List[DownloadGroup]]
    ) -> List[Download]:
        """Test the links of the paths and determine, based on which links work,
        which path to go for.

        Args:
            link_paths (List[List[DownloadGroup]]): The link paths.

        Raises:
            EnqueuingDownloadFailure: Failed to extract downloads because no
                links were working or they're all rate limited.

        Returns:
            List[Download]: A list of downloads.
        """
        any_limit_reached = False
        for path in link_paths:
            pending = [
                (
                    group,
                    [
                        (service, link)
                        for service, links in group['links'].items()
                        for link in links
                    ],
                    0
                )
                for group in path
            ]
            downloads: List[Download] = []

            while pending:
                candidates = run(self.__purify_download_groups(pending))

                next_pending = []
                for (group, links, _), (
                    candidate, next_index, unavailable
                ) in iter_commit(zip(pending, candidates)):
                    if unavailable:
                        any_limit_reached = True
                    if candidate is None:
                        continue

                    download, try_next, rate_limited = self.__create_download(
                        group,
                        candidate
                    )
                    if rate_limited:
                        any_limit_reached = True

                    if download is not None:
                        downloads.append(download)
                    elif try_next and next_index < len(links):
                        next_pending.append((group, links, next_index))

                pending = next_pending

            if downloads:
                LOGGER.debug(f'Chosen links: {downloads}')
                return downloads

        # Nothing worked
        if any_limit_reached:
            raise EnqueuingDownloadFailure(
                EnqueuingDownloadFailureReason.ONLY_RATE_LIMITED_LINKS
            )
        else:
            raise EnqueuingDownloadFailure(
                EnqueuingDownloadFailureReason.NO_WORKING_LINKS
            )

    def get_downloads(self) -> List[Download]:
        soup = self.__fetch_page()
        self._web_title = _get_title(soup)

        download_groups = self.__get_download_groups(soup)

        link_paths = self.__create_link_paths(download_groups)
        if not link_paths:
            raise EnqueuingDownloadFailure(
                EnqueuingDownloadFailureReason.NO_MATCHES
            )

        working_downloads = self.__test_paths(link_paths)

        return working_downloads
