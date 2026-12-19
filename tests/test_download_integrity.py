"""Only synthetic bytes, non-networking HTTP doubles and temporary download roots."""
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from downloader import Downloader, ManifestManager, sanitize_name
from runner import run_pipeline
from tronclass_client import Course, DownloadableFile, TronClassClient, download_allowed, homework_uploads

MEDIA = "https://media2.szu.edu.cn/example?signature=do-not-print"
FILE = DownloadableFile(1, "实验.pdf", MEDIA, 4, "课件/资料", "courseware", course_id=8, modified="v1")


def response(content=b"abcd", code=200, headers=None):
    r = MagicMock(status_code=code, headers=headers or {})
    r.iter_content.return_value = [content]
    r.json.return_value = content if isinstance(content, dict) else {}
    return r


class TransferTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.http = MagicMock()
        self.loader = Downloader(self.root, self.http, account=13)
        self.target = self.root / "课程/课件/资料/实验.pdf"

    def get(self, item=FILE, body=b"abcd", *, loader=None, code=200, headers=None):
        self.http.get.return_value = response(body, code, headers)
        return (loader or self.loader).download_file("课程", item, max_retries=1, progress=lambda *_: None)

    def test_identity_collisions_and_local_edits(self):
        self.assertEqual(self.loader.status("课程", FILE), "new")
        self.assertTrue(self.get()[0])
        self.assertEqual(self.loader.status("课程", FILE), "downloaded")
        self.assertIn("增量跳过", self.get()[1])
        self.http.get.assert_called_once()
        other = replace(FILE, file_id=2)
        self.assertEqual(self.loader.status("课程", other), "conflict")
        self.assertTrue(self.get(other, b"diff")[0])
        revised = replace(FILE, modified="v2")
        self.assertEqual(self.loader.status("课程", revised), "updated")
        self.assertTrue(self.get(revised, b"edit")[0])
        self.target.write_bytes(b"note")
        self.assertTrue(self.get(replace(FILE, course_id=99), b"cid9")[0])
        self.assertTrue(self.get(FILE, b"uid9", loader=Downloader(self.root, self.http, account=99))[0])
        self.assertEqual(self.target.read_bytes(), b"note")
        self.assertEqual({p.read_bytes() for p in self.root.rglob("*.pdf")},
                         {b"note", b"diff", b"edit", b"cid9", b"uid9"})

    def test_equal_size_edit_is_never_treated_as_an_exact_cache_hit(self):
        self.assertTrue(self.get()[0])
        self.target.write_bytes(b"note")
        self.assertEqual(self.loader.status("课程", FILE), "conflict")
        self.assertTrue(self.get()[0])
        self.assertEqual(self.target.read_bytes(), b"note")
        self.assertEqual(self.loader.status("课程", FILE), "downloaded")

    def test_share_index_between_workflow_and_manual_download(self):
        local = self.root / "待办" / "8" / "实验.pdf"
        local.parent.mkdir(parents=True)
        local.write_bytes(b"info")
        index = ManifestManager(self.root)
        index.register(13, 8, 1, FILE.file_name, 4, "v1", local)
        self.assertEqual(self.loader.status("课程", FILE), "downloaded")
        self.assertFalse(self.get()[0])
        self.http.get.assert_not_called()
        self.assertIsNone(index.find(13, 8, 1, FILE.file_name, 4, "v2"))
        self.assertIsNone(index.find(12, 8, 1, FILE.file_name, 4, "v1"))
        self.assertTrue(self.get(replace(FILE, file_id=2))[0])
        self.assertEqual(index.find(13, 8, "2", FILE.file_name, 4, "v1"), self.target)

    def test_old_urls_removed_and_concurrent_writers_merge(self):
        m = self.loader.manifest.manifest_file
        m.write_text(json.dumps({"1": {"path": "课程/课件/资料/实验.pdf", "size": 4, "url": MEDIA}}))
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"old!")
        managers = [ManifestManager(self.root) for _ in range(6)]
        self.assertNotIn("signature", m.read_text("utf-8"))
        self.assertEqual(self.loader.status("课程", FILE), "conflict")
        def save(i):
            managers[i].register(4, 1, i+1, FILE.file_name, 4, "v1", self.target)
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(save, range(6)))
        self.assertEqual(len(json.loads(m.read_text("utf-8"))), 7)
        self.assertNotIn("do-not-print", m.read_text("utf-8"))

    def test_html_json_and_foreign_redirects_are_not_saved(self):
        item = replace(FILE, file_size=0)
        for body, headers in ((b"<html>login</html>", {}), (b"error", {"Content-Type": "text/html; charset=UTF-8"}),
                              (b'{"login":true}', {"Content-Type": "application/json"})):
            with self.subTest(headers=headers):
                self.assertFalse(self.get(item, body, headers=headers)[0])
                self.assertFalse(self.target.exists())
        self.http.get.reset_mock()
        self.assertFalse(self.get(item, code=302, headers={"Location": "https://outside.invalid/file"})[0])
        self.http.get.assert_called_once()
        self.assertFalse(self.target.exists())

    def test_stale_partial_cannot_mix_with_new_content(self):
        first = dict(ETag='"v1"', **{"Content-Length": "4"})
        self.assertFalse(self.get(body=b"ab", headers=first)[0])
        self.assertFalse(self.get(body=b"CD", code=206, headers={
            "Content-Range": "bytes 2-3/4", "ETag": '"v2"'})[0])
        self.assertEqual(self.http.get.call_args.kwargs["headers"]["If-Range"], '"v1"')
        self.assertFalse(self.target.exists())
        self.assertTrue(self.get(replace(FILE, modified="v2"), b"ABCD")[0])
        self.assertNotIn("Range", self.http.get.call_args.kwargs["headers"])
        self.assertEqual(self.target.read_bytes(), b"ABCD")

    def test_missing_or_unverifiable_etag_restarts(self):
        for etag in ("", 'W/"v1"'):
            self.assertFalse(self.get(body=b"ab", headers={"ETag": etag})[0])
        self.assertTrue(self.get()[0])
        self.assertTrue(all("Range" not in call.kwargs["headers"] for call in self.http.get.call_args_list))

    def test_unrelated_temporary_names_and_partial_edits_are_preserved(self):
        self.target.parent.mkdir(parents=True)
        part = self.target.with_suffix(".pdf.tmp")
        sidecar = self.target.with_suffix(".pdf.tmp.json")
        part.write_bytes(b"my data")
        sidecar.write_bytes(b"notes")
        self.assertFalse(self.get(body=b"ab", headers={"ETag": '"v1"'})[0])
        other = self.target.with_suffix(".pdf.1.tmp")
        self.assertEqual(other.read_bytes(), b"ab")
        other.write_bytes(b"XX")
        self.assertTrue(self.get()[0])
        self.assertNotIn("Range", self.http.get.call_args.kwargs["headers"])
        self.assertEqual(other.read_bytes(), b"XX")
        self.assertEqual(part.read_bytes(), b"my data")
        self.assertEqual(sidecar.read_bytes(), b"notes")
        self.assertEqual(self.target.read_bytes(), b"abcd")

    def test_restricted_items_never_request_links_or_content(self):
        item = replace(FILE, allowed=False, signed_lookup=True)
        self.assertEqual(self.loader.status("课程", item), "restricted")
        self.assertFalse(self.get(item)[0])
        self.http.get.assert_not_called()

    def test_metadata_and_errors_do_not_contain_urls(self):
        self.assertNotIn("signature", json.dumps(FILE.public()))
        self.assertNotIn("signature", repr(FILE))
        self.http.get.side_effect = requests.ConnectionError(MEDIA)
        self.assertNotIn("signature", str(self.get()))

    def test_cli_returns_failure_but_never_prints_signed_links(self):
        files = [FILE, replace(FILE, allowed=False)]
        with patch.object(TronClassClient, "get_courseware_files", return_value=files), \
                patch.object(TronClassClient, "get_homework_files", side_effect=RuntimeError(MEDIA)), \
                patch.object(Downloader, "download_file", return_value=(False, MEDIA, MEDIA)) as download, \
                redirect_stdout(io.StringIO()) as out:
            self.assertFalse(run_pipeline(self.http, self.root, [Course(8, "课")], account=13))
        self.assertEqual(download.call_count, 2)
        self.assertNotIn("signature", out.getvalue())
        self.assertIn("课程扫描失败 1", out.getvalue())

    def test_safe_portable_names(self):
        self.assertNotEqual(sanitize_name("con.txt"), "con.txt")
        filename = sanitize_name("图形处理" * 70 + ".pptx")
        self.assertLess(len(filename.encode("utf-8")), 200)
        self.assertTrue(filename.endswith(".pptx"))


class ResourceMetadataTests(unittest.TestCase):
    def setUp(self):
        self.http = MagicMock()
        self.client = TronClassClient(self.http)

    def test_all_terms_paged_and_naturally_sorted(self):
        rows = [dict(id=i, name=f"课程{i}", semester={"code": code, "name": None, "real_name": None},
                     academic_year={"name": "2026-2027"}) for i, code in ((1, "2026-1"), (2, "2026-2"))]
        self.http.get.side_effect = [response({"id": 123}), response({"courses": rows[:1], "pages": 2}),
                                     response({"courses": rows[1:], "pages": 2})]
        courses = self.client.get_enrolled_courses()
        self.assertEqual([c.semester for c in courses], ["2026-2027 第二学期", "2026-2027 第一学期"])
        self.assertEqual(self.client.account, 123)
        self.assertEqual(self.http.get.call_args.kwargs["params"]["page"], 2)
        self.assertNotIn("ongoing", self.http.get.call_args.args[0])

    def test_omit_staff_courses_and_activities_without_hiding_legacy_enrolments(self):
        rows = [dict(id=1, is_teacher=True), dict(id=2, is_student=False), dict(id=3, my_role="ta"),
                dict(id=4, name="课程"), dict(id=5, is_student=True, teachers=[{"name":"讲师"}])]
        self.http.get.side_effect = [response({"id": 123}), response({"courses": rows}),
                                     response({"activities": [dict(id=6, is_teacher=True)]}),
                                     response({"activities": [dict(id=7, role="teacher")]})]
        self.assertEqual([c.course_id for c in self.client.get_enrolled_courses()], [4, 5])
        self.assertEqual(self.client.get_homework_files(4), [])
        self.assertEqual(self.client.get_courseware_files(4), [])
        self.assertEqual(self.http.get.call_count, 4)

    def test_permission_denial_overrides_duplicate_and_parent_grant(self):
        for obj in [dict(allow_download=False), dict(can_download="false"), dict(is_locked=1),
                    dict(data={"allow_download": 0})]:
            self.assertFalse(download_allowed({"allow_download": True}, obj))
        data = dict(uploads=[{"id": 9, "allow_download": True}], attachments=[{"id": 9, "allow_download": False}])
        self.assertFalse(download_allowed(homework_uploads(data)[0]))
        self.http.get.return_value = response({"activities": [dict(id=8, allow_download=False, **data)]})
        item, = self.client.get_courseware_files(7)
        self.assertFalse(item.allowed)
        self.assertFalse(item.download_url)
        self.http.get.assert_called_once()

    def test_preview_links_do_not_grant_access_and_signed_urls_are_lazy(self):
        sample = {"id": 16, "title": "一", "uploads": [
            {"id": 5, "name": "课件", "allow_download": True},
            {"id": 6, "name": "受限", "allow_download": False, "download_url": MEDIA},
            {"id": 7, "name": "未知", "preview_url": "https://outside.invalid/?file=abc"}]}
        self.http.get.side_effect = [response({"activities": [sample]}), response({"url": MEDIA})]
        permitted, denied, legacy = self.client.get_courseware_files(5)
        self.http.get.assert_called_once()
        self.assertFalse(denied.allowed)
        self.assertFalse(denied.signed_lookup)
        self.assertFalse(legacy.signed_lookup)
        self.assertFalse(legacy.allowed)
        self.assertEqual(self.client.resolve_download_url(permitted), MEDIA)
        self.assertEqual(self.http.get.call_count, 2)
        with self.assertRaises(PermissionError):
            self.client.resolve_download_url(denied)
        self.assertEqual(self.http.get.call_count, 2)

    def test_repeated_page_and_missing_total_do_not_signal_success(self):
        for body in ({"courses": [{"id": 1, "name": "一"}], "pages": 2},
                     {"courses": [{"id": 1, "name": "一"}], "pages": 1, "total": 3}):
            with patch.object(self.client, "_get", side_effect=[{"id": 1}, body, body]):
                with self.assertRaises(RuntimeError):
                    self.client.get_enrolled_courses()
