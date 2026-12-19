"""Offline checks for partial downloads, byte progress and terminal UI events."""
import io
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from downloader import Downloader
from gui_bridge import JSApi
from runner import run_pipeline
from tronclass_client import Course, DownloadableFile


class DesktopDownloads(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.course = Course(1, "课程")
        self.item = DownloadableFile(8, "实验.pdf", "https://media2.szu.edu.cn/fake", 8, "课件/实验")
        self.api = JSApi()
        self.api._session = MagicMock()
        self.api._client = MagicMock()
        self.api._client.get_courseware_files.return_value = [self.item]
        self.api._client.get_homework_files.return_value = []
        self.events = []
        self.api.emit_event = self.events.append
        self.target = self.root / "课程/课件/实验/实验.pdf"
        self.partial = self.target.with_suffix(".pdf.tmp")

    @staticmethod
    def response(chunks, status=200, **headers):
        response = MagicMock(status_code=status, headers=headers)
        response.iter_content.return_value = chunks
        return response

    def worker(self):
        self.events.clear()
        self.api._download_worker([self.course], self.root, True, True)
        self.assertEqual(self.events[-1]["type"], "finished")
        return self.events[-1]

    def test_cancel_and_resume_between_chunks(self):
        def chunks():
            yield b"abcd"
            self.api.cancel_download()
            yield b"efgh"

        first = self.response(chunks(), **{"Content-Length": "8", "ETag": '"v1"'})
        second = self.response([b"efgh"], 206, **{"Content-Range": "bytes 4-7/8", "ETag": '"v1"'})
        self.api._session.get.side_effect = [first, second]
        self.assertTrue(self.worker()["cancelled"])
        self.assertEqual(self.partial.read_bytes(), b"abcd")
        self.assertFalse(self.target.exists())
        first.close.assert_called_once()
        self.assertFalse(any(e.get("percent") == 100 for e in self.events))
        self.api._download_cancel.clear()
        self.assertEqual(self.worker()["downloaded"], 1)
        self.assertEqual(self.api._session.get.call_args.kwargs["headers"]["Range"], "bytes=4-")
        self.assertEqual(self.target.read_bytes(), b"abcdefgh")
        self.assertFalse(self.partial.exists())
        self.assertTrue(any(e.get("file_percent") == 50 for e in self.events))
        second.close.assert_called_once()

    def test_byte_progress_is_throttled(self):
        self.api._session.get.return_value = self.response([b"a"] * 8, **{"Content-Length": "8", "ETag": '"v1"'})
        with patch("gui_bridge.time.monotonic", side_effect=[0, .02, .04, .06, .25, .26, .27, .28, .29]):
            self.assertEqual(self.worker()["downloaded"], 1)
        updates = [e for e in self.events if "bytes_done" in e]
        self.assertLess(len(updates), 8)
        half = next(e for e in updates if e["bytes_done"] == 4)
        self.assertEqual((half["bytes_total"], half["file_percent"], half["percent"]), (8, 50, 50))
        self.assertTrue(half["speed"])
        self.assertEqual(updates[-1]["bytes_done"], 8)

    def test_scan_failure_and_invalid_directory(self):
        self.api._client.get_courseware_files.side_effect = RuntimeError("offline")
        self.assertEqual(self.worker()["failed"], 1)
        self.assertFalse(any(e.get("percent") == 100 for e in self.events))
        self.root = self.root / "file"
        self.root.touch()
        self.assertEqual(self.worker()["failed"], 1)

    def test_bad_resume_response_preserves_partial_data(self):
        self.partial.parent.mkdir(parents=True)
        self.partial.write_bytes(b"abcd")
        rest = self.response([b"efgh"], 206, **{"Content-Range": "bytes 3-6/8"})
        self.api._session.get.return_value = rest
        result = Downloader(self.root, self.api._session).download_file("课程", self.item, max_retries=1)
        self.assertFalse(result[0])
        self.assertEqual(self.partial.read_bytes(), b"abcd")
        self.assertFalse(self.target.exists())
        rest.close.assert_called_once()

    def test_retry_success_removes_failure(self):
        results = [(False, "failed", "offline"), (True, "done", None)]
        with patch.object(Downloader, "download_file", side_effect=results):
            result = self.worker()
        self.assertEqual((result["failed"], result["downloaded"]), (0, 1))

    def test_failed_retry_counted_once(self):
        with patch.object(Downloader, "download_file", return_value=(False, "failed", "offline")) as download:
            result = self.worker()
        self.assertEqual(download.call_count, 2)
        self.assertEqual(result["failed"], 1)
        self.assertFalse(any(e.get("percent") == 100 for e in self.events))

    def test_preserve_same_name_folders(self):
        (self.root / "课程/作业/实验").mkdir(parents=True)
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"original")
        self.api._session.get.return_value = self.response([b"new file"], **{"Content-Length": "8"})
        self.assertEqual(self.worker()["downloaded"], 1)
        with patch("runner.TronClassClient", return_value=self.api._client), redirect_stdout(io.StringIO()):
            run_pipeline(self.api._session, self.root, [self.course])
        self.assertEqual(self.target.read_bytes(), b"original")
        self.assertTrue(any(p.read_bytes() == b"new file" for p in self.root.rglob("*.pdf")))

    def test_cancel_during_backoff(self):
        cancel = threading.Event()
        self.api._session.get.side_effect = IOError("offline")
        with patch.object(cancel, "wait", return_value=True) as wait:
            result = Downloader(self.root, self.api._session).download_file("课程", self.item, cancel=cancel)
        self.assertFalse(result[0])
        wait.assert_called_once()
        self.api._session.get.assert_called_once()
