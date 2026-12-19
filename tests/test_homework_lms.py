"""Offline wire-contract tests. Every requests transport call is intercepted."""
import json
import io
import tempfile
import unittest
from collections import deque
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch

import requests
from PIL import Image

from auth import create_base_session
from config import BASE_URL
from homework_lms import Assignment, Attachment, HomeworkLMS, LiveSubmission, RichImage, plain_text

DUE = "2099-01-02T15:59:00Z"
TODO = {
    "id": 20, "course_id": 10, "course_name": "示例课程", "title": "实验报告",
    "type": "homework", "end_time": DUE, "is_student": True, "is_locked": False,
}
TASK = Assignment(10, 20, "示例课程", "实验报告", "homework", DUE)
ACTIVITY = {
    **TODO, "user_submit_count": 0, "is_closed": False, "is_in_progress": True,
    "published": True, "is_started": True, "submit_by_group": False,
    "data": {"homework_type": "file_upload", "mode": "normal"},
}
MEDIA = "https://media2.szu.edu.cn/test/"
HISTORY = "/api/activities/20/students/30/submission_list"
SUBMIT = "/api/course/activities/20/submissions"
RECEIPT = {
    "id": 50, "is_draft": False, "submitted_at": "2026-12-01T01:02:03Z",
    "uploads": [{"id": 40}],
}


class OfflineLMS(unittest.TestCase):
    def setUp(self):
        self.expected = deque()
        self.sent = []
        # Prepare real JSON/multipart bodies and exercise CampusSession header filtering.
        # No credentials, environment proxies, network adapters or sockets are used.
        transport = patch.object(requests.Session, "send", side_effect=self.respond)
        transport.start()
        self.addCleanup(transport.stop)
        session = create_base_session()
        session.trust_env = False
        session.headers["X-SESSION-ID"] = "offline-test"
        self.addCleanup(session.close)
        self.lms = HomeworkLMS(session)

    def expect(self, method, url, data, status=200):
        if url.startswith("/"):
            url = BASE_URL + url
        self.expected.append((method, url, data, status))

    def respond(self, request, **kwargs):
        self.sent.append(request)
        self.assertTrue(self.expected, f"Unexpected {request.method} {request.url}")
        method, url, data, status = self.expected.popleft()
        self.assertEqual((method, url), (request.method, request.url))
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertTrue(kwargs["timeout"])
        self.assertEqual("X-SESSION-ID" in request.headers, url.startswith(BASE_URL + "/"))
        if isinstance(data, Exception):
            raise data
        response = requests.Response()
        response.status_code = status
        if status == 302 and isinstance(data, str):
            response.headers["Location"] = data
        if isinstance(data, bytes):
            response.headers["Content-Type"] = "application/octet-stream"
        elif isinstance(data, str):
            response.headers["Content-Type"] = "text/html"
            data = data.encode()
        else:
            response.headers["Content-Type"] = "application/json"
            data = json.dumps(data).encode()
        response._content = data
        response._content_consumed = True
        return response

    def tearDown(self):
        # Don't dump an entire binary fixture into a CI log on a missed request.
        self.assertEqual(len(self.expected), 0, "有未发出的模拟请求")


class ReadTests(OfflineLMS):
    def test_download_rejects_links_including_parent_and_dangling_target(self):
        file = Attachment.parse({"id": 1, "name": "实验.txt", "size": 4, "allow_download": True})
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "资料"
            target = root / file.key
            target.mkdir(parents=True)
            alias = base / "link"
            alias.symlink_to(root, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "符号链接"):
                self.lms.download(file, alias)
            (target / file.name).symlink_to(base / "missing.txt")
            with self.assertRaisesRegex(ValueError, "符号链接"):
                self.lms.download(file, root)
            self.assertFalse((base / "missing.txt").exists())

    def test_rich_images_are_restricted_and_deduplicated(self):
        path = "/api/uploads/99/in-rich-content"
        forbidden = [f"http://lms.szu.edu.cn{path}", f"https://other.example{path}", path + "?q=1",
                     path + "?created_at=2026-12-19T19:34:50Z&x=1", path + "?created_at=wrong",
                     path + "#fragment", "//lms.szu.edu.cn" + path, path.replace("99", "0"), "data:image/png,abc"]
        rejected = []
        plain_text("".join(f'<img src="{src}" data-id="99">' for src in forbidden), rejected)
        self.assertFalse(rejected)
        raw = ("".join(f'<img src="{src}" data-id="99">' for src in forbidden)
               + f'<img src="{BASE_URL}:443{path}" data-id="123"><img src="{path}">'
               + '<img src="/api/uploads/88/in-rich-content">')
        self.expect("GET", "/api/activities/20", {
            **ACTIVITY, "uploads": [{"id": 88, "allow_download": False}],
            "data": dict(ACTIVITY["data"], description=raw)})
        task = self.lms.detail(TASK)
        denied, image = task.attachments
        self.assertIsInstance(image, RichImage)
        self.assertEqual(image.id, 99)
        self.assertEqual(task.description.count(image.name), 2)
        self.assertNotIn("other.example", task.description)
        with self.assertRaises(PermissionError):
            self.lms.download(denied, Path("."))
        files = []
        marker = plain_text("".join(f'<img src="/api/uploads/{n}/in-rich-content">' for n in range(1, 10)), files)
        self.assertEqual(len(files), 8)
        self.assertIn("超过", marker)

    def test_rich_image_does_not_hide_submission_restriction(self):
        raw = '无需提交。<img src="/api/uploads/99/in-rich-content">'
        self.expect("GET", "/api/activities/20", {
            **ACTIVITY, "data": dict(ACTIVITY["data"], description=raw)})
        self.assertIn("无需提交", self.lms.detail(TASK).restriction())

    def test_rich_image_redirect_and_pixel_only_reencoding(self):
        for fmt in ("PNG", "JPEG"):
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as tmp:
                buf = io.BytesIO()
                Image.new("RGB", (4, 3), "white").save(buf, format=fmt)
                endpoint = "/api/uploads/99/in-rich-content"
                stamp = "2026-12-19T19:34:50Z" if fmt == "JPEG" else ""
                if stamp:
                    endpoint += "?created_at=" + stamp
                files = []
                plain_text(f'<img src="{BASE_URL}:443{endpoint}">', files)
                image, = files
                self.assertEqual(image.created_at, stamp)
                self.expect("GET", endpoint, MEDIA + "img?signature=fake", 302)
                self.expect("GET", MEDIA + "img?signature=fake", buf.getvalue() + b"never-copy")
                path = self.lms.download(image, Path(tmp))
                with Image.open(path) as result:
                    self.assertEqual(result.format, "PNG")
                    self.assertEqual(result.size, (4, 3))
                self.assertNotIn(b"never-copy", path.read_bytes())
                self.assertEqual(self.lms.download(image, Path(tmp)), path)

    def test_rich_image_rejects_redirects_and_invalid_data(self):
        endpoint = "/api/uploads/99/in-rich-content"
        image = RichImage(99, "正文图片_99.png", 0, "", True)
        with tempfile.TemporaryDirectory() as tmp:
            for target in ("https://evil.example", "/api/profile", endpoint + "?x=2"):
                self.expect("GET", endpoint, target, 302)
                with self.assertRaises(ValueError):
                    self.lms.download(image, Path(tmp))
            for _ in range(4):
                self.expect("GET", endpoint, endpoint, 302)
            with self.assertRaises(ValueError):
                self.lms.download(image, Path(tmp))
            for data in (b"fake png", b"x" * (8 * 1024 * 1024 + 1)):
                self.expect("GET", endpoint, data)
                with self.assertRaises(ValueError):
                    self.lms.download(image, Path(tmp))
            self.expect("GET", endpoint, b"fake oversized image")
            with patch("homework_lms.Image.open") as decoder, self.assertRaises(ValueError):
                src = decoder.return_value.__enter__.return_value
                src.width, src.height = 4001, 3000
                self.lms.download(image, Path(tmp))
            src.convert.assert_not_called()
            self.assertFalse(any(p.is_file() for p in Path(tmp).rglob("*")))

    def test_paginated_todos_and_activity_resources(self):
        self.expect("GET", "/api/todos", {"pages": 2, "todo_list": [TODO]})
        self.expect("GET", "/api/todos?page=2", {
            "pages": 2, "total": 3, "todo_list": [
                TODO, dict(TODO, id=21, type="quiz"), dict(TODO, id=22, is_locked=True),
            ],
        })
        task, quiz, locked = self.lms.todos()
        self.assertEqual(task, TASK)
        self.assertEqual(task.id, "10-20")
        for restricted in [quiz, locked]:
            self.assertTrue(self.lms.detail(restricted).restriction())

        self.expect("GET", "/api/activities/20", {
            **ACTIVITY, "uploads": [{"id": 1, "name": "说明.txt", "size": 8}],
            "attachments": [{"upload_id": "2", "file_name": "附件.docx", "file_size": "123"}],
            "data": {
                **ACTIVITY["data"],
                "description": "<p>提交 PDF</p><script>ignore</script><p>附源码</p>",
                "other_resources": [{"id": 1}, {"id": 3, "name": "数据.csv"}],
            },
        })
        detail = self.lms.detail(task)
        self.assertFalse(detail.restriction())
        self.assertEqual(detail.description, "提交 PDF\n附源码")
        self.assertEqual([(a.id, a.name, a.size) for a in detail.attachments],
                         [(1, "说明.txt", 8), (2, "附件.docx", 123), (3, "数据.csv", 0)])
        self.assertNotEqual(detail.revision, task.revision)

    def test_student_feed_filters_roles_before_loading_details(self):
        self.expect("GET", "/api/todos", {"pages": 2, "total": 3, "todo_list": [
            dict(TODO, id=16, is_student=False), dict(TODO, id=17, is_student=None)]})
        self.expect("GET", "/api/todos?page=2", {"pages": 2, "total": 3, "todo_list": [TODO]})
        self.assertEqual(self.lms.todos(), [TASK])
        self.expect("GET", "/api/activities/20", dict(ACTIVITY, is_student=False))
        with self.assertRaises(PermissionError):
            self.lms.detail(TASK)
        self.expect("GET", "/api/course/10/coursewares?page=1&page_size=50", {"activities": [
            dict(is_student=False, uploads=[dict(id=1, allow_download=True)])]})
        self.assertEqual(self.lms.courseware(10), [])

    def test_personal_history_only_uses_session_owner(self):
        self.expect("GET", "/api/profile", {"id": 30})
        with self.assertRaises(PermissionError):
            self.lms.submissions(TASK, 31)
        self.expect("GET", HISTORY, {"list": [RECEIPT]})
        self.assertEqual(self.lms.submissions(TASK, 30), [RECEIPT])

    def test_bad_dashboard_never_means_zero_todos(self):
        for data, status, error in [
            ({}, 302, PermissionError), ("login", 200, RuntimeError),
            ({"todo_list": None}, 200, ValueError),
            ({"todo_list": [], "total": 1}, 200, RuntimeError),
        ]:
            with self.subTest(data=data), self.assertRaises(error):
                self.expect("GET", "/api/todos", data, status)
                self.lms.todos()

    def test_restrictions_and_identity(self):
        for changes in [
            {"title": "实验一（无需网上提交）"}, {"due_at": "2000-01-01T01:00:00+08:00"},
            {"due_at": "invalid"}, {"kind": "exam"},
        ]:
            self.assertTrue(replace(TASK, **changes).restriction())
        for changes in [
            {"user_submit_count": 1}, {"user_submit_count": None}, {"submit_by_group": True},
            {"is_closed": True}, {"is_in_progress": False}, {"is_started": False},
            {"published": False}, {"data": dict(ACTIVITY["data"], homework_type="text")},
            {"data": dict(ACTIVITY["data"], description="<p>本实验无需提交。</p>")},
        ]:
            with self.subTest(changes=changes):
                self.expect("GET", "/api/activities/20", {**ACTIVITY, **changes})
                self.assertTrue(self.lms.detail(TASK).restriction())
        for field in ("course_id", "id", "type"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.expect("GET", "/api/activities/20", {**ACTIVITY, field: 999})
                self.lms.detail(TASK)

    def test_courseware_excludes_assessments_and_non_downloadable(self):
        self.expect("GET", "/api/course/10/coursewares?page=1&page_size=50", {"activities": [
            {"type": "exam", "uploads": [{"id": 1}]},
            {"type": "homework", "uploads": [{"id": 2}]},
            {"type": "material", "uploads": [{"id": 3, "allow_download": False}, {"id": 4, "allow_download": True}, {"id": 5}]},
        ]})
        self.assertEqual([f.id for f in self.lms.courseware(10)], [4])

    def test_denied_parent_overrides_files_and_inline_images(self):
        item = {"id": 1, "name": "实验.txt", "size": 4, "allow_download": True}
        self.expect("GET", "/api/activities/20", {
            **ACTIVITY, "uploads": [item],
            "data": dict(ACTIVITY["data"], can_download=False,
                         description='<img src="/api/uploads/8/in-rich-content">')})
        files = self.lms.detail(TASK).attachments
        self.assertEqual(len(files), 2)
        for file in files:
            self.assertFalse(file.allowed)
            with self.assertRaises(PermissionError):
                self.lms.download(file, Path("."))
        self.expect("GET", "/api/course/10/coursewares?page=1&page_size=50", {"activities": [
            {"type": "material", "allow_download": "false", "uploads": [item]}]})
        self.assertEqual(self.lms.courseware(10), [])

    def test_unconfirmed_permission_makes_no_request(self):
        file = Attachment.parse({"id": 1, "name": "实验.txt", "size": 4})
        self.assertFalse(file.allowed)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(PermissionError, "确认"):
            self.lms.download(file, Path(tmp))

    def test_explicit_school_link_validates_redirects_and_rejects_disguised_login(self):
        url = "/api/uploads/1/download"
        file = Attachment.parse({"id": 1, "name": "实验.txt", "size": 4, "download_url": url})
        with tempfile.TemporaryDirectory() as tmp:
            self.expect("GET", url, b"<html><form>login")
            with self.assertRaisesRegex(RuntimeError, "登录"):
                self.lms.download(file, Path(tmp))
            self.expect("GET", url, "https://outside.example/other", 302)
            with self.assertRaises(ValueError):
                self.lms.download(file, Path(tmp))
            self.expect("GET", url, MEDIA + "1", 302)
            self.expect("GET", MEDIA + "1", b"abcd")
            self.assertEqual(self.lms.download(file, Path(tmp)).read_bytes(), b"abcd")
        alt = replace(file, download_url=MEDIA + "?signature=private")
        self.assertNotIn("private", repr(alt))
        self.assertEqual(alt.key, file.key)
        self.assertEqual(replace(TASK, attachments=(file,)).revision, replace(TASK, attachments=(alt,)).revision)

    def test_download_cache_integrity_and_allowed_hosts(self):
        file = Attachment.parse({"id": 1, "name": "实验.txt", "size": 4, "allow_download": True})
        endpoint = "/api/uploads/1/download-url-for-ai"
        url = MEDIA + "file?signature=fake"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(PermissionError):
                self.lms.download(replace(file, allowed=False), root)
            for invalid in ["http://media2.szu.edu.cn/x", "https://media2.szu.edu.cn.example.org/x"]:
                self.expect("GET", endpoint, {"url": invalid})
                with self.assertRaises(ValueError):
                    self.lms.download(file, root)
            for data, error in [(b"abc", ValueError), ("login", RuntimeError)]:
                self.expect("GET", endpoint, {"url": url})
                self.expect("GET", url, data)
                with self.assertRaises(error):
                    self.lms.download(file, root)
                self.assertFalse(any(path.is_file() for path in root.rglob("*")))
            self.expect("GET", endpoint, {"url": url})
            self.expect("GET", url, b"abcd")
            path = self.lms.download(file, root)
            self.assertEqual(path.read_bytes(), b"abcd")
            self.assertEqual(self.lms.download(file, root), path)
            self.assertNotEqual(file.key, replace(file, modified="updated").key)


class SubmissionTests(OfflineLMS):
    def test_no_wire_request_for_restricted_or_empty_assignment(self):
        for assignment, files in [
            (replace(TASK, due_at="2000-01-01T12:00:00Z"), {"报告.pdf": b"x"}),
            (replace(TASK, restricted="仅查看"), {"报告.pdf": b"x"}),
            (replace(TASK, title="实验（线下提交）"), {"报告.pdf": b"x"}),
            (TASK, {}), (TASK, {"报告.pdf": b"x", "data.txt": b""}),
        ]:
            with self.subTest(assignment=assignment, files=files), self.assertRaises(ValueError):
                LiveSubmission(self.lms).submit(assignment, files, 30)
        self.assertFalse(self.sent)

    def test_upload_rejects_external_or_redirected_destinations(self):
        self.expect("POST", "/api/uploads", {"id": 40, "upload_url": "https://example.org/media"})
        with self.assertRaises(ValueError):
            LiveSubmission(self.lms).submit(TASK, {"报告.pdf": b"x"}, 30)
        self.expect("POST", "/api/uploads", {"id": 40, "upload_url": MEDIA + "40"})
        self.expect("PUT", MEDIA + "40", b"", 302)
        with self.assertRaises(RuntimeError):
            LiveSubmission(self.lms).submit(TASK, {"报告.pdf": b"x"}, 30)

    def upload(self, uid=40):
        url = MEDIA + str(uid)
        self.expect("POST", "/api/uploads", {"id": uid, "upload_url": url}, 201)
        self.expect("PUT", url, b"", 204)

    def recheck(self):
        self.expect("GET", "/api/profile", {"id": 30})
        self.expect("GET", "/api/todos", {"todo_list": [TODO]})
        self.expect("GET", "/api/activities/20", ACTIVITY)
        self.expect("GET", HISTORY, {"list": []})

    def test_multipart_upload_and_receipt_for_all_files(self):
        files = {"报告.pdf": b"mock-pdf", "data.txt": b"mock-text"}
        self.upload(40)
        self.upload(41)
        self.recheck()
        self.expect("POST", SUBMIT, {})
        self.expect("GET", HISTORY, {"list": [dict(RECEIPT, uploads=[{"id": 41}, {"id": 40}])]})
        uploader = LiveSubmission(self.lms)
        expected = []
        uploader.before_submit = expected.extend
        self.assertEqual(uploader.submit(TASK, files, 30), "50")
        self.assertEqual(expected, [40, 41])
        for i, (name, content) in enumerate(files.items()):
            meta = json.loads(self.sent[2 * i].body)
            self.assertEqual((meta["name"], meta["size"]), (name, len(content)))
            upload = self.sent[2 * i + 1]
            header = f"Content-Type: {upload.headers['Content-Type']}\r\n\r\n".encode()
            body = BytesParser(policy=policy.default).parsebytes(header + upload.body)
            self.assertEqual(body.get_content_type(), "multipart/form-data")
            (part,) = body.iter_parts()
            self.assertEqual(part.get_param("name", header="Content-Disposition"), "file")
            self.assertEqual(part.get_filename(), name)
            self.assertEqual(part.get_payload(decode=True), content)
        self.assertEqual(json.loads(self.sent[-2].body),
                         {"uploads": [40, 41], "comment": "", "slides": [], "is_draft": False})

    def test_no_retry_for_unverified_receipt(self):
        for rows in [[], [dict(RECEIPT, uploads=[{"id": 999}])], [dict(RECEIPT, is_draft=True)],
                     [dict(RECEIPT, submitted_at=None)]]:
            with self.subTest(rows=rows), self.assertRaises(RuntimeError):
                self.upload()
                self.recheck()
                self.expect("POST", SUBMIT, {})
                self.expect("GET", HISTORY, rows)
                LiveSubmission(self.lms).submit(TASK, {"报告.pdf": b"x"}, 30)

    def test_no_post_if_account_assignment_or_history_changed(self):
        for changed in ("account", "revision", "history", "removed", "locked"):
            with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                self.upload()
                self.expect("GET", "/api/profile", {"id": 99 if changed == "account" else 30})
                if changed != "account":
                    todos = [] if changed == "removed" else [dict(TODO, is_locked=changed == "locked")]
                    self.expect("GET", "/api/todos", {"todo_list": todos})
                if changed in ("revision", "history"):
                    activity = dict(ACTIVITY, title="新版") if changed == "revision" else ACTIVITY
                    self.expect("GET", "/api/activities/20", activity)
                if changed == "history":
                    self.expect("GET", HISTORY, [RECEIPT])
                LiveSubmission(self.lms).submit(TASK, {"报告.pdf": b"x"}, 30)

    def test_no_retry_after_submission_timeout(self):
        self.upload()
        self.recheck()
        self.expect("POST", SUBMIT, requests.Timeout("offline"))
        with self.assertRaises(requests.Timeout):
            LiveSubmission(self.lms).submit(TASK, {"报告.pdf": b"x"}, 30)


if __name__ == "__main__":
    unittest.main()
