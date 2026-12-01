import unittest
from typing import Any, Dict, List, Union
from unittest.mock import MagicMock, patch

from backend.base.custom_exceptions import (ClientNotWorking,
                                            CredentialInvalid,
                                            DownloadLinkBroken,
                                            InvalidKeyValue)
from backend.base.definitions import (BrokenClientReason, DownloadState,
                                      IssueData, QueryKeys, SearchAction,
                                      SearchIterationStats, SpecialVersion,
                                      VolumeData)
from backend.implementations.external_client_manager import \
    _validate_priority
from backend.implementations.external_clients.usenet import common
from backend.implementations.external_clients.usenet.NZBGet import NZBGet
from backend.implementations.external_clients.usenet.SABnzbd import SABnzbd
from backend.implementations.indexer_client_manager import \
    _validate_categories
from backend.implementations.indexer_clients.usenet import Newznab
from backend.implementations.query_builders.Usenet import UsenetQueryBuilder
from backend.implementations.search_action_planner import SearchActionPlanner

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">
<channel>
    <newznab:response offset="0" total="2"/>
    <item>
        <title>Batman.001.2016.Digital</title>
        <link>https://indexer/getnzb/1</link>
        <comments>https://indexer/details/1#comments</comments>
        <pubDate>Tue, 01 Dec 2026 10:00:00 +0000</pubDate>
        <enclosure url="https://indexer/getnzb/1" length="1000" type="application/x-nzb"/>
        <newznab:attr name="size" value="2000"/>
    </item>
    <item>
        <title>No link</title>
    </item>
</channel>
</rss>"""


class NewznabParsing(unittest.TestCase):
    def test_clean_release_title(self):
        cases = {
            'Batman.001.2016.Digital': 'Batman 001 (2016) Digital',
            'Batman_001_2016': 'Batman 001 (2016)',
            'Batman 001 (2016) (Digital)': 'Batman 001 (2016) (Digital)',
            # The first word is part of the title, not a year
            '2000.AD.Prog.2001': '2000 AD Prog (2001)',
        }
        for input, expected in cases.items():
            self.assertEqual(Newznab._clean_release_title(input), expected)

    def test_parse_response(self):
        items, offset, total = Newznab._parse_response(RSS)
        self.assertEqual((offset, total), (0, 2))
        # Item without link is skipped
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['title'], 'Batman.001.2016.Digital')
        self.assertEqual(items[0]['link'], 'https://indexer/getnzb/1')
        self.assertEqual(items[0]['web_link'], 'https://indexer/details/1')
        # newznab:attr size is preferred over enclosure length
        self.assertEqual(items[0]['size'], 2000)
        self.assertIsNotNone(items[0]['pub_date'])

    def test_parse_errors(self):
        with self.assertRaises(CredentialInvalid):
            Newznab._parse_response(
                '<error code="100" description="Incorrect user credentials"/>'
            )

        with self.assertRaises(ClientNotWorking) as e:
            Newznab._parse_response(
                '<error code="500" description="Request limit reached"/>'
            )
        self.assertEqual(e.exception.reason, BrokenClientReason.RATE_LIMITED)

        with self.assertRaises(ClientNotWorking) as e:
            Newznab._parse_response('<html>Not newznab</html>')
        self.assertEqual(
            e.exception.reason,
            BrokenClientReason.FAILED_PROCESSING_RESPONSE
        )

        with self.assertRaises(ClientNotWorking):
            Newznab._parse_response('not xml at all')

    def test_release_title_cache_is_capped(self):
        Newznab.RELEASE_TITLES.clear()
        with patch.object(Newznab, 'RELEASE_TITLES_LIMIT', 3):
            for i in range(5):
                Newznab.remember_release_title(f'link{i}', f'title{i}', i)

        self.assertEqual(
            list(Newznab.RELEASE_TITLES), ['link2', 'link3', 'link4']
        )
        Newznab.RELEASE_TITLES.clear()

    def test_categories(self):
        self.assertEqual(Newznab.parse_categories(None), '7030')
        self.assertEqual(Newznab.parse_categories('7000'), '7000')

        self.assertEqual(_validate_categories(' 7030, 7000 ,'), '7030,7000')
        self.assertIsNone(_validate_categories(''))
        self.assertIsNone(_validate_categories(None))
        with self.assertRaises(InvalidKeyValue):
            _validate_categories('comics')
        with self.assertRaises(InvalidKeyValue):
            _validate_categories(7030)

    def test_priority(self):
        self.assertEqual(_validate_priority('high'), 'high')
        self.assertIsNone(_validate_priority(''))
        self.assertIsNone(_validate_priority(None))
        with self.assertRaises(InvalidKeyValue):
            _validate_priority('urgent')


class UsenetQueries(unittest.TestCase):
    def _keys(self, issue_number: Union[str, None]) -> QueryKeys:
        return QueryKeys(
            titles=['Batman: Rebirth'],
            year=2016,
            volume_number=1,
            special_version=SpecialVersion.NORMAL,
            issue_number=issue_number
        )

    def test_issue_queries(self):
        qb = UsenetQueryBuilder()
        first = qb.next_query(SearchAction.SEARCH_ISSUE, self._keys('1'))
        self.assertEqual(first['query'], 'Batman Rebirth 001')
        self.assertEqual(first['total_available_variations'], 3)

        second = qb.next_query(
            SearchAction.NEXT_QUERY_VARIATION, self._keys('1')
        )
        self.assertEqual(second['query'], 'Batman Rebirth 1')

    def test_unpaddable_issue_number(self):
        qb = UsenetQueryBuilder()
        first = qb.next_query(SearchAction.SEARCH_ISSUE, self._keys('1A'))
        self.assertEqual(first['query'], 'Batman Rebirth 1A')
        # No duplicate padded query
        self.assertEqual(first['total_available_variations'], 2)

    def test_volume_query(self):
        qb = UsenetQueryBuilder()
        first = qb.next_query(SearchAction.SEARCH_VOLUME, self._keys(None))
        self.assertEqual(first['query'], 'Batman Rebirth 2016')


class IndividualIssueSearchLimit(unittest.TestCase):
    def _planner(
        self,
        wanted: List[int],
        limit: Union[int, None]
    ) -> SearchActionPlanner:
        volume = VolumeData(
            id=1, comicvine_id=1, title='Batman', alt_title=None, year=2016,
            volume_number=1, description='', site_url='', publisher=None,
            monitored=True, monitor_new_issues=True, root_folder=1,
            folder='', custom_folder=False,
            special_version=SpecialVersion.NORMAL,
            special_version_locked=False, last_cv_fetch=0
        )
        issues = [
            IssueData(
                id=i, volume_id=1, comicvine_id=i, issue_number=str(i),
                calculated_issue_number=float(i), title=None, date=None,
                description='', monitored=True, files=[]
            )
            for i in range(1, 11)
        ]
        return SearchActionPlanner(volume, issues, wanted, limit)

    def _after_volume_search(self, remaining: int, limit: Union[int, None]):
        wanted = list(range(1, 11))
        planner = self._planner(wanted, limit)
        action, _ = planner.next_action()
        self.assertEqual(action, SearchAction.SEARCH_VOLUME)

        # Volume search found some issues, but not all
        planner.process_stats(SearchIterationStats(
            result_count=1, matched_count=1, new_match_count=1,
            next_page_available=False,
            remaining_wanted_issues=wanted[:remaining],
            total_available_variations=1
        ))
        action, _ = planner.next_action()
        return action

    def test_too_many_remaining(self):
        self.assertEqual(
            self._after_volume_search(remaining=9, limit=5),
            SearchAction.STOP
        )

    def test_few_remaining(self):
        self.assertEqual(
            self._after_volume_search(remaining=3, limit=5),
            SearchAction.SEARCH_ISSUE
        )

    def test_no_limit(self):
        self.assertEqual(
            self._after_volume_search(remaining=9, limit=None),
            SearchAction.SEARCH_ISSUE
        )


def _fake_response(status: int, content: bytes) -> MagicMock:
    response = MagicMock()
    response.status_code = status
    response.ok = 200 <= status < 300
    response.content = content
    response.text = content.decode()
    return response


class FetchNZB(unittest.TestCase):
    def _fetch(self, status: int, content: bytes) -> bytes:
        session = MagicMock()
        session.__enter__.return_value.get.return_value = _fake_response(
            status, content
        )
        with patch.object(common, 'Session', return_value=session):
            return common.fetch_nzb('https://indexer/getnzb/1')

    def test_success(self):
        nzb = b'<?xml version="1.0"?><nzb></nzb>'
        self.assertEqual(self._fetch(200, nzb), nzb)

    def test_broken_link(self):
        with self.assertRaises(DownloadLinkBroken):
            self._fetch(404, b'Not found')
        with self.assertRaises(DownloadLinkBroken):
            self._fetch(200, b'<html>Not an NZB</html>')

    def test_limit_reached(self):
        with self.assertRaises(ClientNotWorking) as e:
            self._fetch(
                200, b'<error code="501" description="Download limit reached"/>'
            )
        self.assertEqual(e.exception.reason, BrokenClientReason.RATE_LIMITED)

    def test_refused(self):
        with self.assertRaises(ClientNotWorking) as e:
            self._fetch(403, b'Forbidden')
        self.assertEqual(e.exception.reason, BrokenClientReason.ACCESS_DENIED)

    def test_dupe_key_is_stable(self):
        self.assertEqual(common.dupe_key('a'), common.dupe_key('a'))
        self.assertNotEqual(common.dupe_key('a'), common.dupe_key('b'))

    def test_dedicated_folder(self):
        self.assertEqual(
            common.dedicated_folder(
                '/downloads/comics/Batman 001 (2016)', 'Batman 001 (2016)', 'X'
            ),
            '/downloads/comics/Batman 001 (2016)'
        )
        # Shared folder must never be used
        self.assertIsNone(common.dedicated_folder(
            '/downloads/comics', 'Batman 001 (2016)', 'X'
        ))
        self.assertIsNone(common.dedicated_folder(None, 'Batman', 'X'))


def _client(cls: Any, responses: Dict[str, Any]) -> Any:
    "Create a client without a database, with fake API responses"
    client = cls.__new__(cls)
    client._category = None
    client._priority = None
    client.statuses = {}
    client._api = lambda method, *args, **kwargs: responses[method]
    return client


class NZBGetStatuses(unittest.TestCase):
    def test_states(self):
        client = _client(NZBGet, {
            'listgroups': [
                {'NZBID': 1, 'Status': 'DOWNLOADING', 'FileSizeLo': 1000,
                    'RemainingSizeLo': 250, 'PausedSizeLo': 0},
                {'NZBID': 2, 'Status': 'UNPACKING', 'FileSizeLo': 1000,
                    'RemainingSizeLo': 0, 'PausedSizeLo': 0},
            ],
            'history': [
                {'NZBID': 3, 'Status': 'SUCCESS/ALL', 'NZBName': 'Batman 001',
                    'FinalDir': '', 'DestDir': '/dl/kapowarr/Batman 001',
                    'FileSizeLo': 1000},
                {'NZBID': 4, 'Status': 'FAILURE/PAR', 'NZBName': 'Batman 002',
                    'DestDir': '/dl/kapowarr/Batman 002'},
                {'NZBID': 5, 'Status': 'DELETED/MANUAL', 'NZBName': 'x'},
                {'NZBID': 6, 'Status': 'SUCCESS/ALL', 'NZBName': 'Batman 003',
                    'DestDir': '/dl/kapowarr'},
            ],
            'status': {'DownloadRate': 500},
        })
        client.statuses = {str(i): None for i in range(1, 8)}
        client._update_statuses()
        s = client.statuses

        self.assertEqual(s['1']['state'], DownloadState.DOWNLOADING_STATE)
        self.assertEqual(s['1']['progress'], 75.0)
        self.assertEqual(s['1']['speed'], 500)

        # Post-processing
        self.assertEqual(s['2']['state'], DownloadState.DOWNLOADING_STATE)
        self.assertEqual(s['2']['progress'], 100.0)
        self.assertEqual(s['2']['speed'], 0)

        self.assertEqual(s['3']['state'], DownloadState.IMPORTING_STATE)
        self.assertEqual(s['3']['path'], '/dl/kapowarr/Batman 001')

        self.assertEqual(s['4']['state'], DownloadState.FAILED_STATE)
        self.assertIsNone(s['5'])  # Deleted by user
        # Shared folder is not imported
        self.assertEqual(s['6']['state'], DownloadState.IMPORTING_STATE)
        self.assertIsNone(s['6']['path'])
        self.assertIsNone(s['7'])  # Unknown


class SABnzbdStatuses(unittest.TestCase):
    def test_states(self):
        client = _client(SABnzbd, {
            'queue': {'queue': {'kbpersec': '2.0', 'slots': [
                {'nzo_id': 'a', 'status': 'Downloading', 'percentage': '40',
                    'mb': '1.0'},
                {'nzo_id': 'b', 'status': 'Paused', 'percentage': '0',
                    'mb': '1.0'},
            ]}},
            'history': {'history': {'slots': [
                {'nzo_id': 'c', 'status': 'Completed', 'name': 'Batman 001',
                    'storage': '/dl/kapowarr/Batman 001', 'bytes': 100},
                {'nzo_id': 'd', 'status': 'Failed', 'name': 'Batman 002',
                    'fail_message': 'Out of retention'},
                {'nzo_id': 'e', 'status': 'Extracting', 'name': 'Batman 003'},
            ]}},
        })
        client.statuses = {k: None for k in 'abcdef'}
        client._update_statuses()
        s = client.statuses

        self.assertEqual(s['a']['state'], DownloadState.DOWNLOADING_STATE)
        self.assertEqual(s['a']['progress'], 40.0)
        self.assertEqual(s['a']['speed'], 2048)
        self.assertEqual(s['a']['size'], 1024 * 1024)
        self.assertEqual(s['b']['state'], DownloadState.PAUSED_STATE)
        self.assertEqual(s['c']['state'], DownloadState.IMPORTING_STATE)
        self.assertEqual(s['c']['path'], '/dl/kapowarr/Batman 001')
        self.assertEqual(s['d']['state'], DownloadState.FAILED_STATE)
        self.assertEqual(s['e']['state'], DownloadState.DOWNLOADING_STATE)
        self.assertIsNone(s['f'])


class ConcurrentPolling(unittest.TestCase):
    "Every download polls its client from its own thread"

    def _run(self, lock: Any) -> List[BaseException]:
        from itertools import count
        from sys import getswitchinterval, setswitchinterval
        from threading import Thread

        ids = count(1)
        client = _client(NZBGet, {})
        client.status_lock = lock
        client.last_update = 0.0

        def fake_api(method: str, *args: Any) -> Any:
            if method == 'append':
                return next(ids)
            if method == 'status':
                return {'DownloadRate': 0}
            if method == 'listgroups':
                return [
                    {'NZBID': int(i), 'Status': 'DOWNLOADING'}
                    for i in list(client.statuses)
                ]
            return []

        client._api = fake_api
        errors: List[BaseException] = []

        def poll() -> None:
            try:
                for _ in range(300):
                    client.last_update = 0.0
                    client.get_download('1')
            except BaseException as e:
                errors.append(e)

        def add() -> None:
            try:
                for _ in range(300):
                    client.add_download('https://indexer/nzb', '/x', 'Name')
            except BaseException as e:
                errors.append(e)

        with patch(
            'backend.implementations.external_clients.usenet.NZBGet.fetch_nzb',
            return_value=b'<nzb></nzb>'
        ), patch(
            'backend.implementations.external_clients.usenet.NZBGet.dupe_key',
            side_effect=lambda link: str(next(ids))
        ):
            # Switch between threads very often, to make a race likely
            old_interval = getswitchinterval()
            setswitchinterval(1e-6)
            try:
                threads = [Thread(target=poll), Thread(target=add)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
            finally:
                setswitchinterval(old_interval)
        return errors

    def test_polling_while_adding(self):
        from threading import RLock
        self.assertEqual(self._run(RLock()), [])
