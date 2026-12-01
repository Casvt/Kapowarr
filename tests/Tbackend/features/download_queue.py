import unittest
from sys import getswitchinterval, setswitchinterval
from threading import Event, Thread
from typing import Any, List
from unittest.mock import MagicMock

from backend.base.definitions import Download, DownloadState, ExternalDownload
from backend.features.download_queue import DownloadHandler


def _handler(max_direct: int, max_external: int) -> Any:
    "A download handler without database, with the given limits"
    handler = object.__new__(DownloadHandler)
    handler.queue = []
    handler.settings = MagicMock()
    handler.settings.sv.concurrent_direct_downloads = max_direct
    handler.settings.sv.concurrent_external_downloads = max_external
    return handler


def _download(external: bool, release: Event) -> Any:
    "A queued download whose thread runs until `release` is set"
    download = MagicMock(spec=ExternalDownload if external else Download)
    download.state = DownloadState.QUEUED_STATE
    download.download_thread = Thread(target=release.wait, daemon=True)
    return download


def _started(downloads: List[Any]) -> int:
    return sum(d.download_thread.ident is not None for d in downloads)


class ConcurrentDownloads(unittest.TestCase):
    def setUp(self):
        self.release = Event()

    def tearDown(self):
        self.release.set()

    def test_external_limit(self):
        handler = _handler(max_direct=1, max_external=2)
        downloads = [_download(True, self.release) for _ in range(5)]
        handler.queue.extend(downloads)

        handler._process_queue()
        self.assertEqual(_started(downloads), 2)

        # Calling again doesn't start more
        handler._process_queue()
        self.assertEqual(_started(downloads), 2)

        # One finished and left the queue -> the next one starts
        handler.queue.remove(downloads[0])
        handler._process_queue()
        self.assertEqual(_started(downloads), 3)
        self.assertIsNotNone(downloads[2].download_thread.ident)

    def test_unlimited(self):
        handler = _handler(max_direct=0, max_external=0)
        downloads = (
            [_download(True, self.release) for _ in range(5)]
            + [_download(False, self.release) for _ in range(5)]
        )
        handler.queue.extend(downloads)
        handler._process_queue()
        self.assertEqual(_started(downloads), 10)

    def test_limits_are_separate(self):
        handler = _handler(max_direct=1, max_external=1)
        direct = [_download(False, self.release) for _ in range(3)]
        external = [_download(True, self.release) for _ in range(3)]
        handler.queue.extend(direct + external)
        handler._process_queue()
        self.assertEqual(_started(direct), 1)
        self.assertEqual(_started(external), 1)

    def test_direct_download_post_processing_frees_slot(self):
        handler = _handler(max_direct=1, max_external=0)
        downloads = [_download(False, self.release) for _ in range(2)]
        handler.queue.extend(downloads)
        handler._process_queue()
        self.assertEqual(_started(downloads), 1)

        # While importing, the next download may already start
        downloads[0].state = DownloadState.IMPORTING_STATE
        handler._process_queue()
        self.assertEqual(_started(downloads), 2)

    def test_many_threads_at_once(self):
        # Download threads call this when they finish. A download must never
        # be started twice (that raises RuntimeError in its caller).
        handler = _handler(max_direct=3, max_external=3)
        downloads = (
            [_download(True, self.release) for _ in range(150)]
            + [_download(False, self.release) for _ in range(150)]
        )
        handler.queue.extend(downloads)

        errors: List[BaseException] = []

        def process() -> None:
            try:
                for _ in range(50):
                    handler._process_queue()
            except BaseException as e:
                errors.append(e)

        # Switch between threads very often, to make a race likely
        old_interval = getswitchinterval()
        setswitchinterval(1e-6)
        try:
            for _ in range(20):
                callers = [Thread(target=process) for _ in range(8)]
                for t in callers:
                    t.start()
                for t in callers:
                    t.join()
                # Free all slots, so the next round starts new downloads
                for d in downloads:
                    if d.download_thread.ident is not None and d in handler.queue:
                        handler.queue.remove(d)
        finally:
            setswitchinterval(old_interval)

        self.assertEqual(errors, [])
