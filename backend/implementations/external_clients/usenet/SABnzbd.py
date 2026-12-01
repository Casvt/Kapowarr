# -*- coding: utf-8 -*-

"""
SABnzbd client, using its HTTP API. Supports SABnzbd v3+.

Docs: https://sabnzbd.org/wiki/configuration/4.3/api
"""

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

MIN_VERSION = 3

PRIORITY_MAPPING = {
    DownloadPriority.LOW: -1,
    DownloadPriority.NORMAL: 0,
    DownloadPriority.HIGH: 1,
    DownloadPriority.FORCE: 2
}

QUEUE_STATE_MAPPING = {
    'Queued': DownloadState.QUEUED_STATE,
    'Grabbing': DownloadState.QUEUED_STATE,
    'Fetching': DownloadState.QUEUED_STATE,
    'Propagating': DownloadState.QUEUED_STATE,
    'Paused': DownloadState.PAUSED_STATE,
    'Downloading': DownloadState.DOWNLOADING_STATE
    # Any other state (Checking, QuickCheck, etc.) is post-processing,
    # so it also maps to downloading, as it isn't done yet.
}

HISTORY_LIMIT = 200
"The amount of history entries to fetch when updating the statuses"


@ExternalClients.register_client(
    DownloadType.USENET, 'SABnzbd',
    (
        ECF.TITLE, ECF.ENABLED, ECF.BASE_URL, ECF.API_TOKEN,
        ECF.CATEGORY, ECF.PRIORITY
    )
)
class SABnzbd(BaseExternalClient):
    def __init__(self, client_id: int) -> None:
        super().__init__(client_id)

        self.ssn = Session()
        self.last_update: float = 0.0
        self.statuses: Dict[str, Union[Dict[str, Any], None]] = {}
        return

    # region Helpers
    @staticmethod
    def _call(
        ssn: Session,
        base_url: str,
        api_token: Union[str, None],
        mode: str,
        params: Union[Dict[str, Any], None] = None,
        files: Union[Dict[str, Any], None] = None
    ) -> Dict[str, Any]:
        """Call the SABnzbd API.

        Args:
            ssn (Session): The session to use.
            base_url (str): The base URL of the SABnzbd instance.
            api_token (Union[str, None]): The API key.
            mode (str): The API mode (e.g. 'queue').
            params (Union[Dict[str, Any], None], optional): Extra parameters.
                Defaults to None.
            files (Union[Dict[str, Any], None], optional): Files to upload.
                The request will be a POST request when given.
                Defaults to None.

        Raises:
            ClientNotWorking: Can't connect to client or unexpected response.
            CredentialInvalid: The API key is invalid.

        Returns:
            Dict[str, Any]: The response.
        """
        all_params = {
            **(params or {}),
            'mode': mode,
            'output': 'json',
            'apikey': api_token or ''
        }
        try:
            if files:
                response = ssn.post(
                    f'{base_url}/api', params=all_params, files=files
                )
            else:
                response = ssn.get(f'{base_url}/api', params=all_params)

        except RequestException:
            LOGGER.exception("Can't connect to SABnzbd instance: ")
            raise ClientNotWorking(BrokenClientReason.CONNECTION_ERROR)

        if 'api key' in response.text[:200].lower() and (
            'incorrect' in response.text[:200].lower()
            or 'required' in response.text[:200].lower()
        ):
            LOGGER.error("Failed to authenticate for SABnzbd instance")
            raise CredentialInvalid

        if response.status_code in (401, 403):
            raise CredentialInvalid

        if not response.ok:
            LOGGER.error(
                f"Not connected to SABnzbd instance: {response.status_code}"
            )
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)

        try:
            data = response.json()
        except ValueError:
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)

        if not isinstance(data, dict):
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)

        if data.get('status') is False:
            LOGGER.error(
                f"SABnzbd returned an error for {mode}: {data.get('error')}"
            )
            raise ClientNotWorking(
                BrokenClientReason.FAILED_PROCESSING_RESPONSE
            )

        return data

    def _api(
        self,
        mode: str,
        params: Union[Dict[str, Any], None] = None,
        files: Union[Dict[str, Any], None] = None
    ) -> Dict[str, Any]:
        return self._call(
            self.ssn, self.base_url, self.api_token, mode, params, files
        )

    def _queue_slots(self, **params: Any) -> List[Dict[str, Any]]:
        return self._api('queue', params).get('queue', {}).get('slots', [])

    def _history_slots(self, **params: Any) -> List[Dict[str, Any]]:
        return (
            self._api('history', {'limit': HISTORY_LIMIT, **params})
            .get('history', {})
            .get('slots', [])
        )

    def _find_existing(self, key: str) -> Union[str, None]:
        """Find a download in the queue or history that was added by us
        earlier (e.g. before Kapowarr restarted).

        Args:
            key (str): The key that we put in the name of the download.

        Returns:
            Union[str, None]: The nzo_id, if found.
        """
        for slot in self._queue_slots(search=key):
            if key in slot.get('filename', ''):
                return slot['nzo_id']

        for slot in self._history_slots(search=key):
            if key in slot.get('name', ''):
                return slot['nzo_id']

        return None

    def _update_statuses(self) -> None:
        queue = self._api('queue').get('queue', {})
        slots = {
            s['nzo_id']: s
            for s in queue.get('slots', [])
        }
        history = {
            h['nzo_id']: h
            for h in self._history_slots(
                category=self.category or Constants.EXTERNAL_DOWNLOAD_TAG,
                nzo_ids=','.join(self.statuses)
            )
        }
        try:
            download_rate = int(float(queue.get('kbpersec') or 0) * 1024)
        except ValueError:
            download_rate = 0

        for nzo_id in self.statuses:
            if nzo_id in slots:
                slot = slots[nzo_id]
                status = slot.get('status', '')
                state = QUEUE_STATE_MAPPING.get(
                    status, DownloadState.DOWNLOADING_STATE
                )
                try:
                    progress = float(slot.get('percentage') or 0)
                    size = int(float(slot.get('mb') or 0) * 1024 * 1024)
                except ValueError:
                    progress, size = 0.0, -1

                if status not in QUEUE_STATE_MAPPING:
                    # Post-processing
                    progress = 100.0

                self.statuses[nzo_id] = {
                    'size': size,
                    'progress': round(min(max(progress, 0.0), 100.0), 2),
                    'speed': (
                        download_rate
                        if state == DownloadState.DOWNLOADING_STATE
                        and status in QUEUE_STATE_MAPPING
                        else 0
                    ),
                    'state': state,
                    'path': None
                }

            elif nzo_id in history:
                entry = history[nzo_id]
                status = entry.get('status', '')

                if status == 'Completed':
                    state = DownloadState.IMPORTING_STATE
                elif status == 'Failed':
                    LOGGER.warning(
                        "SABnzbd download %s failed: %s",
                        nzo_id, entry.get('fail_message')
                    )
                    state = DownloadState.FAILED_STATE
                else:
                    # Still post-processing (Verifying, Extracting, etc.)
                    state = DownloadState.DOWNLOADING_STATE

                self.statuses[nzo_id] = {
                    'size': int(entry.get('bytes') or -1),
                    'progress': 100.0,
                    'speed': 0,
                    'state': state,
                    'path': (
                        dedicated_folder(
                            entry.get('storage'),
                            entry.get('name', ''),
                            'SABnzbd'
                        )
                        if state == DownloadState.IMPORTING_STATE
                        else None
                    )
                }

            else:
                self.statuses[nzo_id] = None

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
        # SABnzbd decides the target folder itself (based on the category).
        # We read back where it put the files once it's done.
        key = dupe_key(download_link)

        existing_id = self._find_existing(key)
        if existing_id is not None:
            LOGGER.debug(
                f"Download already in SABnzbd with ID {existing_id}"
            )
            self.statuses[existing_id] = None
            self._update_statuses()
            return existing_id

        content = fetch_nzb(download_link)

        # The key is put in the name so that we can find the download back
        # after a restart. Files are renamed when importing anyway.
        nzb_name = (
            (download_name or 'Kapowarr download').replace('/', ' ')
            + f' {key}'
        )
        result = self._api(
            'addfile',
            {
                'nzbname': nzb_name,
                'cat': self.category or Constants.EXTERNAL_DOWNLOAD_TAG,
                'priority': PRIORITY_MAPPING[self.priority]
            },
            files={
                'name': (f'{nzb_name}.nzb', content, 'application/x-nzb')
            }
        )

        nzo_ids = result.get('nzo_ids') or []
        if not nzo_ids:
            LOGGER.error(f"SABnzbd failed to add NZB: {result}")
            raise ClientNotWorking(
                BrokenClientReason.FAILED_PROCESSING_RESPONSE
            )

        nzo_id: str = nzo_ids[0]
        self.statuses[nzo_id] = None
        self._update_statuses()
        return nzo_id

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
        for mode in ('queue', 'history'):
            try:
                self._api(mode, {
                    'name': 'delete', 'value': download_id, 'del_files': 1
                })
            except ClientNotWorking:
                # Not in this list
                pass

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
        ssn = Session()
        version = str(
            cls._call(ssn, base_url, api_token, 'version').get('version', '')
        )
        LOGGER.debug(f"SABnzbd version: {version}")

        try:
            major = int(version.split('.')[0])
        except ValueError:
            raise ClientNotWorking(BrokenClientReason.NOT_CLIENT_INSTANCE)

        if major < MIN_VERSION:
            raise ClientNotWorking(BrokenClientReason.VERSION_NOT_SUPPORTED)

        # The version call doesn't need the API key, so check it separately
        cls._call(ssn, base_url, api_token, 'queue', {'limit': 1})
        return
