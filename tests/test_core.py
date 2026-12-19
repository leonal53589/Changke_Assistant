"""
Unit tests for Changke_Fetch core modules
"""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from downloader import Downloader, ManifestManager, sanitize_name
from runner import analyze_failure_reason
from tronclass_client import DownloadableFile, TronClassClient
from main import parse_selection


class TestSanitizeName(unittest.TestCase):
    def test_sanitize_illegal_characters(self):
        raw = '第1章: 计算机图形学/概论*?"<>|测试. '
        cleaned = sanitize_name(raw)
        self.assertNotIn(':', cleaned)
        self.assertNotIn('/', cleaned)
        self.assertNotIn('*', cleaned)
        self.assertNotIn('?', cleaned)
        self.assertNotIn('"', cleaned)
        self.assertNotIn('<', cleaned)
        self.assertNotIn('>', cleaned)
        self.assertNotIn('|', cleaned)
        self.assertFalse(cleaned.endswith('.'))
        self.assertFalse(cleaned.endswith(' '))

    def test_empty_fallback(self):
        self.assertEqual(sanitize_name(""), "unnamed")
        self.assertEqual(sanitize_name("   "), "unnamed")


class TestManifestManager(unittest.TestCase):
    def test_manifest_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            mgr = ManifestManager(root)
            test_file = root / "test.pptx"
            test_file.write_text("dummy content")

            self.assertFalse(mgr.is_downloaded("123", test_file, expected_size=13))
            
            mgr.record_download("123", test_file, size=13, url="https://example.com/file")
            self.assertIn("123", mgr.records)
            self.assertEqual(mgr.records["123"]["size"], 13)

            mgr2 = ManifestManager(root)
            self.assertIn("123", mgr2.records)
            self.assertTrue(mgr2.is_downloaded("123", test_file, expected_size=13))
            self.assertFalse(mgr2.is_downloaded("123", test_file, expected_size=999))

    def test_manifest_does_not_accept_file_or_directory_links(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            mgr = ManifestManager(root)
            folder = root / "资料"
            folder.mkdir()
            file = folder / "课件.txt"
            file.write_bytes(b"abc")
            mgr.record_download("1", file, size=3)
            (root / "link.txt").symlink_to(file)
            (root / "linked").symlink_to(folder, target_is_directory=True)
            for link in (root / "link.txt", root / "linked" / file.name):
                with self.subTest(link=link):
                    self.assertFalse(mgr.is_downloaded("1", link))
                    with self.assertRaises(ValueError):
                        mgr.record_download("1", link, size=3)
                    with self.assertRaises(ValueError):
                        mgr.register(1, 2, 3, file.name, 3, "", link)
            self.assertTrue(mgr.is_downloaded("1", file))


class TestDownloaderRetryAndIntegrity(unittest.TestCase):
    def setUp(self):
        self.mock_session = MagicMock()

    def test_download_success(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            downloader = Downloader(root, self.mock_session)

            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.headers = {"Content-Length": "12"}
            mock_resp.iter_content.return_value = [b"hello ", b"world!"]
            self.mock_session.get.return_value = mock_resp

            item = DownloadableFile(
                file_id="f1",
                file_name="doc.txt",
                download_url="https://media2.szu.edu.cn/doc.txt",
                relative_dir="课件/第1章",
            )
            ok, msg, err = downloader.download_file("测试课程", item)
            self.assertTrue(ok)
            self.assertIsNone(err)
            target = root / "测试课程" / "课件" / "第1章" / "doc.txt"
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_text(), "hello world!")

    def test_download_integrity_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            downloader = Downloader(root, self.mock_session)

            # 模拟服务器标明 100 字节，实际只返回了 5 字节（网络截断）
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.headers = {"Content-Length": "100"}
            mock_resp.iter_content.return_value = [b"short"]
            self.mock_session.get.return_value = mock_resp

            item = DownloadableFile(
                file_id="f2",
                file_name="corrupt.zip",
                download_url="https://media2.szu.edu.cn/corrupt.zip",
                relative_dir="作业/实验一",
            )
            with patch("time.sleep"):  # 避免测试耗时
                ok, msg, err = downloader.download_file("测试课程", item, max_retries=2)
            self.assertFalse(ok)
            self.assertIn("不完整", err)


class TestFailureReasonAnalysis(unittest.TestCase):
    def test_timeout_analysis(self):
        msg = analyze_failure_reason("HTTPSConnectionPool(host='media2.szu.edu.cn'): Read timed out.", "https://media2.szu.edu.cn/file.zip")
        self.assertIn("媒体服务器", msg)
        self.assertIn("超时", msg)


class TestTronClassClientExtractUrl(unittest.TestCase):
    def setUp(self):
        self.mock_session = MagicMock()
        self.client = TronClassClient(self.mock_session)

    def test_direct_url(self):
        obj = {"download_url": "https://lms.szu.edu.cn/files/lecture1.pptx"}
        url = self.client.extract_download_url(obj)
        self.assertEqual(url, "https://lms.szu.edu.cn/files/lecture1.pptx")

    def test_failed_scans_are_distinct_from_empty_courses(self):
        for invalid in (None, "<html>login</html>", {"error": "denied"}):
            with self.subTest(result=invalid), patch.object(self.client, "_get", return_value=invalid):
                for scan in (self.client.get_courseware_files, self.client.get_homework_files):
                    with self.assertRaises(RuntimeError):
                        scan(123)
        with patch.object(self.client, "_get", return_value={"activities": []}):
            self.assertEqual(self.client.get_courseware_files(123), [])
            self.assertEqual(self.client.get_homework_files(123), [])
        with patch.object(self.client, "_get", side_effect=[None, {"activities": []}]):
            self.assertEqual(self.client.get_courseware_files(123), [])

    def test_imported_homework_files(self):
        file = {"id": 17, "name": "说明.doc", "url": "/files/17"}
        activity = {"id": 3, "title": "任务", "uploads": [file],
                    "data": {"other_resources": [file, dict(file, id=18, name="指导.pdf")]}}
        with patch.object(self.client, "_get", return_value={"homework_activities": [activity]}):
            files = self.client.get_homework_files(123)
        self.assertEqual([f.file_name for f in files], ["说明.doc", "指导.pdf"])

    def test_preview_url_is_not_a_download_grant(self):
        encoded_param = "https%3A%2F%2Flms.szu.edu.cn%2Fapi%2Fuploads%2Freference%2Fdocument%2F12345%2Fdownload"
        obj = {
            "preview_url": f"https://lms.szu.edu.cn/static/pdfjs/web/viewer.html?file={encoded_param}"
        }
        url = self.client.extract_download_url(obj)
        self.assertIsNone(url)
        self.mock_session.get.assert_not_called()


class TestCleanDuplicateHomework(unittest.TestCase):
    def test_clean_duplicate(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            course_dir = root / "测试课程"
            cw_dir = course_dir / "课件"
            hw_dir = course_dir / "作业"

            # 正常课件
            (cw_dir / "第一章").mkdir(parents=True)
            (cw_dir / "第一章" / "slide.pptx").write_text("slide")

            # 误下载到课件的作业文件夹
            (cw_dir / "实验一").mkdir(parents=True)
            (cw_dir / "实验一" / "doc.docx").write_text("doc")

            # 作业目录下的真实作业
            (hw_dir / "实验一").mkdir(parents=True)
            (hw_dir / "实验一" / "doc.docx").write_text("doc")

            downloader = Downloader(root, MagicMock())
            downloader.manifest.records["k1"] = {"path": "测试课程/课件/实验一/doc.docx"}
            downloader.manifest.records["k2"] = {"path": "测试课程/课件/第一章/slide.pptx"}

            cleaned = downloader.clean_duplicate_homework_in_courseware()
            self.assertEqual(len(cleaned), 1)
            self.assertEqual(cleaned[0], "测试课程/课件/实验一")

            # 检查课件/第一章保留，课件/实验一被删除
            self.assertTrue((cw_dir / "第一章").exists())
            self.assertFalse((cw_dir / "实验一").exists())
            # 作业/实验一完好无损
            self.assertTrue((hw_dir / "实验一").exists())
            # 清单更新
            self.assertNotIn("k1", downloader.manifest.records)
            self.assertIn("k2", downloader.manifest.records)


class TestSelectionParser(unittest.TestCase):
    def test_parse_selection(self):
        self.assertEqual(parse_selection("", 10), list(range(1, 11)))
        self.assertEqual(parse_selection("a", 10), list(range(1, 11)))
        self.assertEqual(parse_selection("all", 10), list(range(1, 11)))
        self.assertEqual(parse_selection("1", 10), [1])
        self.assertEqual(parse_selection("1,3,5", 10), [1, 3, 5])
        self.assertEqual(parse_selection("2-4, 7", 10), [2, 3, 4, 7])


if __name__ == "__main__":
    unittest.main()
