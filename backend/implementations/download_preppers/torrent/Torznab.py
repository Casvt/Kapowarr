# -*- coding: utf-8 -*-

from typing import List, Union

from backend.base.custom_exceptions import (DownloadLinkBroken,
                                            EnqueuingDownloadFailure,
                                            ExternalClientNotFound,
                                            IssueNotFound)
from backend.base.definitions import (Download, DownloadClientIdentifier,
                                      DownloadPrepper, DownloadService,
                                      DownloadType,
                                      EnqueuingDownloadFailureReason)
from backend.base.file_extraction import extract_filename_data
from backend.base.helpers import Session
from backend.implementations.download_client_manager import DownloadClients
from backend.implementations.download_prepper_manager import DownloadPreppers
from backend.implementations.indexer_client_manager import IndexerClients


@DownloadPreppers.register_prepper(DownloadType.TORRENT, "Torznab")
class TorznabPrepper(DownloadPrepper):
    @property
    def web_title(self) -> None:
        return None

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
        self.web_link = web_link
        self.indexer_id = indexer_id
        self.title_data = extract_filename_data(
            title,
            assume_volume_number=False,
            fix_year=True
        )
        self.volume_id = volume_id
        self.issue_id = issue_id
        self.force_match = force_match

        self._web_title = None
        return

    def get_downloads(self) -> List[Download]:
        if not self.link.startswith("magnet:?"):
            # HTTP link that redirects to magnet link
            with Session(root_url_to_fs=True) as session:
                response = session.get(
                    self.link,
                    stream=True,
                    allow_redirects=False
                )
            self.link = response.headers.get("Location", "")
            if not self.link.startswith("magnet:?"):
                raise EnqueuingDownloadFailure(
                    EnqueuingDownloadFailureReason.LINK_BROKEN
                )

        try:
            download = DownloadClients.get_client(
                DownloadClientIdentifier.TORRENT
            )(
                download_link=self.link,
                volume_id=self.volume_id,
                covered_issues=self.title_data["issue_number"],
                download_service=DownloadService.TORRENT,
                source_name=IndexerClients.get_client(self.indexer_id).title,
                web_link=self.web_link,
                web_title=None,
                web_sub_title=None,
                forced_match=self.force_match
            )

        except IssueNotFound:
            raise EnqueuingDownloadFailure(
                EnqueuingDownloadFailureReason.NO_MATCHES
            )

        except DownloadLinkBroken:
            raise EnqueuingDownloadFailure(
                EnqueuingDownloadFailureReason.LINK_BROKEN
            )

        except ExternalClientNotFound:
            raise EnqueuingDownloadFailure(
                EnqueuingDownloadFailureReason.NO_DOWNLOAD_CLIENT_AVAILABLE
            )

        return [download]
