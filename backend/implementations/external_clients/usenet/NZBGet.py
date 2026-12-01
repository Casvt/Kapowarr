# -*- coding: utf-8 -*-

"""
NZBGet client, using its JSON-RPC API. Supports NZBGet v18+ (including the
nzbget.com/nzbgetcom forks).

Docs: https://nzbget.com/documentation/api/
"""

from base64 import b64encode
from time import time
from typing import Any, Dict, List, Union

from requests.exceptions import RequestException

from backend.base.custom_exceptions import ClientNotWorking, CredentialInvalid
from backend.base.definitions import (BrokenClientReason, Constants,
                                      DownloadPriority, DownloadState,
                                      DownloadType,
                                      ExternalClientField as ECF)
from backend.base.helpers import Session
from backend.base.logging import LOGGER
from backend.implementations.external_client_manager import (
    BaseExternalClient, ExternalClients, synchronised)
from backend.implementations.external_clients.usenet.common import (
    dedicated_folder, dupe_key, fetch_nzb)

MIN_VERSION = 18
"editqueue with three parameters was introduced in v18"


PRIORITY_MAPPING = {
    DownloadPriority.LOW: -50,
    DownloadPriority.NORMAL: 0,
    DownloadPriority.HIGH: 50,
    DownloadPriority.FORCE: 900
}

QUEUE_STATE_MAPPING = {
    'QUEUED': DownloadState.QUEUED_STATE,
    'PAUSED': DownloadState.PAUSED_STATE,
    'FETCHING': DownloadState.DOWNLOADING_STATE,
    'DOWNLOADING': DownloadState.DOWNLOADING_STATE
    # Any post-processing state (PP_QUEUED, REPAIRING, UNPACKING, etc.)
    # also maps to downloading, as it isn't done yet.
}


def _combine_size(entry: Dict[str, Any], key: str) -> int:
    "NZBGet splits 64 bit sizes into a Lo and Hi 32 bit part"
    return (
        (int(entry.get(f'{key}Hi', 0)) << 32)
        + int(entry.get(f'{key}Lo', 0))
    )


@ExternalClients.register_client(
    DownloadType.USENET, 'NZBGet',
    (
        ECF.TITLE, ECF.ENABLED, ECF.BASE_URL, ECF.USERNAME, ECF.PASSWORD,
        ECF.CATEGORY, ECF.PRIORITY
    )
)
class NZBGet(BaseExternalClient):
    def __init__(self, client_id: int) -> None:
        super().__init__(client_id)

        self.ssn = self._create_session(self.username, self.password)
        self.last_update: float = 0.0
        self.statuses: Dict[str, Union[Dict[str, Any], None]] = {}
        return

    # region Helpers
    @staticmethod
    def _create_session(
        username: Union[str, None],
        password: Union[str, None]
    ) -> Session:
        ssn = Session()
        if username or password:
            ssn.auth = (username or '', password or '')
        return ssn

    @staticmethod
    def _call(
        ssn: Session,
        base_url: str,
        method: str,
        params: Union[List[Any], None] = None
    ) -> Any:
        """Call a method of the NZBGet JSON-RPC API.

        Args:
            ssn (Session): The session to use (with auth set, if needed).
            base_url (str): The base URL of the NZBGet instance.
            method (str): The API method.
            params (Union[List[Any], None], optional): The (positional)
                parameters for the method.
                Defaults to None.

        Raises:
            ClientNotWorking: Can't connect to client or unexpected response.
            CredentialInvalid: Credentials are invalid.

        Returns:
            Any: The value of the 'result' key of the response.
        """
        try:
            response = ssn.post(
                f'{base_url}/jsonrpc',
                json={
                    'version': '1.1',
                    'method': method,
                    'params': params or []
                }
            )

        except RequestException:
            LOGGER.exception("Can't connect to NZBGet instance: ")
            raise ClientNotWorking(BrokenClientReason.CONNECTION_ERROR)

        if response.status_code in (401, 403):
            LOGGER.error("Failed to authenticate for NZBGet instance")
            raise CredentialInvalid

        if not response.ok:
            LOGGER.error(
                f"Not connected to NZBGet instance: {response.status_code}"
            )
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)

        try:
            data = response.json()
        except ValueError:
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)

        if not isinstance(data, dict):
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)

        if data.get('error'):
            LOGGER.error(
                f"NZBGet returned an error for {method}: {data['error']}"
            )
            raise ClientNotWorking(
                BrokenClientReason.FAILED_PROCESSING_RESPONSE
            )

        if 'result' not in data:
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)

        return data['result']

    def _api(self, method: str, params: Union[List[Any], None] = None) -> Any:
        return self._call(self.ssn, self.base_url, method, params)

    def _find_existing(self, key: str) -> Union[str, None]:
        """Find a download in the queue or history that was added by us
        earlier (e.g. before Kapowarr restarted).

        Args:
            key (str): The dupe key we gave the download.

        Returns:
            Union[str, None]: The NZBID, if found.
        """
        for entry in self._api('listgroups', [0]):
            if entry.get('DupeKey') == key:
                return str(entry['NZBID'])

        for entry in self._api('history', [False]):
            if (
                entry.get('DupeKey') == key
                and not str(entry.get('Status', '')).startswith('DELETED')
            ):
                return str(entry['NZBID'])

        return None

    def _update_statuses(self) -> None:
        groups = {
            str(g['NZBID']): g
            for g in self._api('listgroups', [0])
        }
        history: Dict[str, Dict[str, Any]] = {}
        if any(nzb_id not in groups for nzb_id in self.statuses):
            # The history can be large (all downloads of the last 30 days,
            # also of other programs), so only fetch it when needed.
            history = {
                str(h['NZBID']): h
                for h in self._api('history', [False])
                if h.get('Kind', 'NZB') == 'NZB'
            }
        download_rate = int(self._api('status').get('DownloadRate', 0))

        for nzb_id in self.statuses:
            if nzb_id in groups:
                group = groups[nzb_id]
                size = _combine_size(group, 'FileSize')
                remaining = _combine_size(group, 'RemainingSize')
                paused = _combine_size(group, 'PausedSize')
                total = max(size - paused, 1)
                progress = min(
                    max((size - remaining) / total * 100, 0.0),
                    100.0
                )

                status = group.get('Status', '')
                state = QUEUE_STATE_MAPPING.get(
                    status, DownloadState.DOWNLOADING_STATE
                )
                if status not in QUEUE_STATE_MAPPING:
                    # Post-processing
                    progress = 100.0

                self.statuses[nzb_id] = {
                    'size': size,
                    'progress': round(progress, 2),
                    'speed': (
                        download_rate
                        if state == DownloadState.DOWNLOADING_STATE
                        and status in QUEUE_STATE_MAPPING
                        else 0
                    ),
                    'state': state,
                    'path': None
                }

            elif nzb_id in history:
                entry = history[nzb_id]
                status = str(entry.get('Status', ''))
                main_status = status.split('/')[0]

                if main_status == 'DELETED':
                    # Removed by user
                    self.statuses[nzb_id] = None
                    continue

                if (
                    main_status == 'SUCCESS'
                    or status == 'WARNING/SCRIPT'
                ):
                    state = DownloadState.IMPORTING_STATE
                else:
                    LOGGER.warning(
                        f"NZBGet download {nzb_id} failed with status {status}"
                    )
                    state = DownloadState.FAILED_STATE

                self.statuses[nzb_id] = {
                    'size': _combine_size(entry, 'FileSize'),
                    'progress': 100.0,
                    'speed': 0,
                    'state': state,
                    'path': (
                        dedicated_folder(
                            entry.get('FinalDir') or entry.get('DestDir'),
                            entry.get('NZBName', ''),
                            'NZBGet'
                        )
                        if state == DownloadState.IMPORTING_STATE
                        else None
                    )
                }

            else:
                self.statuses[nzb_id] = None

        self.last_update = time()
        return

    # region Interface
    @synchronised
    def add_download(
        self,
        download_link: str,
        target_folder: str,
        download_name: Union[str, None]
    ) -> str:
        # NZBGet decides the target folder itself (DestDir / category
        # DestDir). We read back where it put the files once it's done.
        key = dupe_key(download_link)

        existing_id = self._find_existing(key)
        if existing_id is not None:
            LOGGER.debug(
                f"Download already in NZBGet with ID {existing_id}"
            )
            self.statuses[existing_id] = None
            self._update_statuses()
            return existing_id

        content = fetch_nzb(download_link)

        nzb_name = (download_name or 'Kapowarr download').replace('/', ' ')
        nzb_id = self._api('append', [
            f'{nzb_name}.nzb',  # NZBFilename
            b64encode(content).decode(),  # Content
            self.category or Constants.EXTERNAL_DOWNLOAD_TAG,  # Category
            PRIORITY_MAPPING[self.priority],  # Priority
            False,  # AddToTop
            False,  # AddPaused
            key,  # DupeKey
            0,  # DupeScore
            'FORCE',  # DupeMode
            []  # PPParameters
        ])

        if not isinstance(nzb_id, int) or nzb_id <= 0:
            LOGGER.error(f"NZBGet failed to add NZB: {nzb_id}")
            raise ClientNotWorking(
                BrokenClientReason.FAILED_PROCESSING_RESPONSE
            )

        result = str(nzb_id)
        self.statuses[result] = None
        self._update_statuses()
        return result

    @synchronised
    def get_download(self, download_id: str) -> Union[Dict[str, Any], None]:
        if (
            download_id not in self.statuses
            or self.last_update + Constants.EXTERNAL_CLIENT_UPDATE_INTERVAL
                < time()
        ):
            self.statuses.setdefault(download_id, None)
            self._update_statuses()

        return self.statuses[download_id]

    @synchronised
    def delete_download(self, download_id: str, delete_files: bool) -> None:
        # The download is either in the queue or in the history. Deleting
        # from the queue also removes the partially downloaded files.
        # Downloaded files of finished downloads are removed by Kapowarr.
        self._api('editqueue', ['GroupFinalDelete', '', [int(download_id)]])
        self._api('editqueue', ['HistoryFinalDelete', '', [int(download_id)]])

        self.statuses.pop(download_id, None)
        return

    def on_shutdown(self) -> None:
        return

    @classmethod
    def test(
        cls,
        base_url: str,
        username: Union[str, None] = None,
        password: Union[str, None] = None,
        api_token: Union[str, None] = None
    ) -> None:
        ssn = cls._create_session(username, password)
        version = str(cls._call(ssn, base_url, 'version'))
        LOGGER.debug(f"NZBGet version: {version}")

        try:
            major = int(version.lstrip('vV').split('.')[0].split('-')[0])
        except ValueError:
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)

        if major < MIN_VERSION:
            raise ClientNotWorking(BrokenClientReason.VERSION_NOT_SUPPORTED)

        return
