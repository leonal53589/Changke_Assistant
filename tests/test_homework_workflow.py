"""The only users, files, model responses and submissions here are local doubles."""
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import requests

from downloader import Downloader
from homework_lms import Assignment, Attachment, HomeworkLMS
from homework_service import HomeworkService
from homework_workflow import HomeworkWorkflow, _save, delivery_issues, message
from tronclass_client import DownloadableFile


class PrivacyTest(unittest.TestCase):
    def test_credentials_in_errors_do_not_enter_the_task_index(self):
        for detail in ("https://example.invalid/download?signature=private", "COOKIE: private",
                       "Authorization: Bearer private", "C:" + chr(92) + "Users" + chr(92) + "private",
                       "/home" + "/private/file", "api_key=private", "X-Session-Id: private"):
            self.assertNotIn("private", message(RuntimeError(detail)))
        self.assertEqual(message(ValueError("请核对文件")), "请核对文件")
        self.assertNotIn("private", message(PermissionError(13, "access denied", r"D:\Study\private\data")))
        self.assertEqual(message(PermissionError("提交未启用")), "提交未启用")


class SnapshotTest(unittest.TestCase):
    @patch("homework_workflow.time.sleep")
    def test_windows_reader_briefly_blocks_atomic_replace(self, sleep):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".tasks.json"
            path.write_bytes(b"{}")
            original = Path.replace
            failures = [5, 32, 33]

            def busy(temp, dest):
                self.assertEqual(path.read_bytes(), b"{}")
                if failures:
                    error = PermissionError("busy")
                    error.winerror = failures.pop()
                    raise error
                return original(temp, dest)

            with patch.object(Path, "replace", busy):
                _save(path, {"saved": True})
            self.assertEqual(sleep.call_count, 3)
            self.assertEqual(json.loads(path.read_bytes()), {"saved": True})
            self.assertEqual(list(path.parent.iterdir()), [path])

    @patch("homework_workflow.time.sleep")
    def test_persistent_lock_keeps_old_snapshot_and_non_windows_errors_fail_fast(self, sleep):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".jobs.json"
            path.write_bytes(b"{}")
            for code, retries in ((5, 5), (None, 0)):
                error = PermissionError("denied")
                if code:
                    error.winerror = code
                sleep.reset_mock()
                with patch.object(Path, "replace", side_effect=error), self.assertRaises(PermissionError):
                    _save(path, {"saved": False})
                self.assertEqual(sleep.call_count, retries)
                self.assertEqual(path.read_bytes(), b"{}")
                self.assertEqual(list(path.parent.iterdir()), [path])


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        gemini = patch("homework_service.homework_gemini.detect", return_value=(False, "offline"))
        gemini.start()
        self.addCleanup(gemini.stop)
        detection = patch("homework_service.homework_codex.detect", return_value=(False, "offline"))
        detection.start()
        self.addCleanup(detection.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lms = Mock(spec=HomeworkLMS)
        self.lms.account.return_value = 12
        self.lms.submissions.return_value = []
        self.lms.courseware.return_value = [Attachment(7, "传感器示例.txt", 0, "", True)]
        self.todo = Assignment(111, 222, "课程", "传感器实验", "homework", "2099-12-19T15:59:00Z",
                               "说明测量原理", (Attachment(6, "实验指导.txt", 0, "", True),))
        self.lms.todos.return_value = [self.todo]
        self.lms.detail.side_effect = lambda task: task
        self.lms.download.side_effect = self.download
        env = patch.dict(os.environ, {"CHANGKE_AI_MODEL": "mock",
                                      "CHANGKE_AI_BASE_URL": "http://localhost:8080/v1"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.answer = {"files": [{"name": "作业.docx", "content": "# 原理\n测量方法"}],
                       "complete": True, "checks": ["核对公式"]}
        transport = patch.object(requests.Session, "send", side_effect=self.model_reply)
        self.model = transport.start()
        self.addCleanup(transport.stop)
        submitter = patch("homework_workflow.LiveSubmission")
        self.submission = submitter.start()
        self.addCleanup(submitter.stop)
        self.submission.return_value.submit.return_value = "123"
        self.flow = HomeworkWorkflow(self.lms, 12, self.root)

    @staticmethod
    def download(file, parent):
        parent = parent / file.key  # Match the LMS cache layout, including per-version directories.
        path = parent / file.name
        if not path.exists():
            parent.mkdir(parents=True, exist_ok=True)
            path.write_text("作业正文" if file.id == 6 else "相关讲义", encoding="utf-8")
        return path

    def model_reply(self, request, **kwargs):
        self.assertEqual(request.url, "http://localhost:8080/v1/chat/completions")
        self.assertNotIn("X-SESSION-ID", request.headers)
        self.assertNotIn("Cookie", request.headers)
        self.prompt = json.loads(json.loads(request.body)["messages"][1]["content"])
        r = requests.Response()
        r.status_code = 200
        r._content = json.dumps({"choices": [{"message": {"content": json.dumps(self.answer)}}]}).encode()
        return r

    @property
    def task(self):
        return self.flow.read()["tasks"][self.todo.id]

    def act(self, action, feedback=""):
        self.flow.run(action, self.todo.id, self.task["version"], feedback)

    def test_sync_generates_without_platform_writes_even_after_relaunch(self):
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "generated")
        self.assertIn("作业正文", self.prompt["context"])
        self.assertIn("相关讲义", self.prompt["context"])
        self.assertEqual(len(self.task["materials"]), 1)
        before = self.task["version"]
        self.flow.run("sync")
        self.assertEqual(self.task["version"], before)
        self.assertEqual(self.model.call_count, 1)
        self.lms.account.reset_mock()
        with self.assertRaisesRegex(PermissionError, "未启用提交"):
            self.act("submit")
        with self.assertRaises(ValueError):
            self.act("approve")
        self.lms.account.assert_not_called()
        self.assertNotIn("approved_at", self.task)
        self.flow = HomeworkWorkflow(self.lms, 12, self.root, live=True)
        self.flow.run("sync")
        with self.assertRaises(ValueError):
            self.act("approve")
        self.assertEqual(self.task["status"], "generated")
        self.assertEqual(before, self.task["version"])
        self.model.assert_called_once()
        self.submission.assert_not_called()

    def test_old_states_and_history_migrate_without_modifying_work_or_sending_it(self):
        self.flow.run("sync")
        first = self.task
        self.answer["files"][0]["content"] = "# 第二稿"
        self.act("generate", "补充对照")
        recent = self.task
        original = Path(recent["folder"]) / recent["files"][0]
        body = original.read_bytes()
        state = self.flow.read()
        task = state["tasks"][self.todo.id]
        for current, older in (("review", "simulated"), ("simulated", "review")):
            with self.subTest(status=current):
                task.update(status=current, approved_at="2026-12-01", message="已验收，请重新验收。", checks=["请重新验收。"])
                task["history"][0].update(status=older, approved_at="2026-11-01", message="等待验收。")
                self.flow.index.write_text(json.dumps(state), encoding="utf-8")
                self.lms.reset_mock()
                self.flow = HomeworkWorkflow(self.lms, 12, self.root, live=True)
                migrated = self.task
                self.assertEqual(self.lms.mock_calls, [])
                for item in (migrated, *migrated["history"]):
                    self.assertEqual(item["status"], "generated")
                    self.assertNotIn("approved_at", item)
                    self.assertNotIn("验收", item["message"])
                    self.assertNotIn("验收", "".join(item.get("checks", [])))
                self.flow.run("sync")
                stored = json.loads(self.flow.index.read_text(encoding="utf-8"))["tasks"][self.todo.id]
                self.assertEqual(stored, migrated)
                self.assertEqual(original.read_bytes(), body)
                self.assertEqual(self.task["version"], recent["version"])
                self.act("restore", first["version"])
                self.assertEqual(self.task["status"], "generated")
                self.assertEqual(self.task["files"], first["files"])
        self.assertEqual(self.model.call_count, 2)
        self.submission.assert_not_called()

    def test_read_only_sync_never_calls_model_or_delivery(self):
        self.flow.run("sync", prepare=False)
        self.assertEqual(self.task["status"], "ready")
        del os.environ["CHANGKE_AI_MODEL"]
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "ready")
        self.model.assert_not_called()
        self.submission.assert_not_called()

    def test_interrupted_job_never_repeats_on_timer(self):
        with patch("homework_ai.generate", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                self.flow.run("sync")
        self.assertIn("generating", self.flow.read())
        self.flow = HomeworkWorkflow(self.lms, 12, self.root)
        self.flow.run("sync")
        self.model.assert_not_called()
        self.assertNotIn("generating", self.flow.read())
        self.assertEqual(self.task["status"], "blocked")
        self.assertIn("中断", self.task["message"])
        self.act("generate")
        self.model.assert_called_once()
        self.assertEqual(self.task["status"], "generated")
        self.submission.assert_not_called()

    def test_only_readable_courseware_but_all_homework_files(self):
        package = Attachment(8, "软件包.zip", 500000000, "", True)
        self.lms.courseware.return_value += [package, replace(package, name="过大的讲义.pdf"),
                                             replace(package, name="教学视频.mp4")]
        self.lms.todos.return_value = [replace(self.todo, attachments=(package,))]
        self.flow.run("sync", prepare=False)
        self.assertEqual([call.args[0].name for call in self.lms.download.call_args_list],
                         ["软件包.zip", "传感器示例.txt"])

    def test_manual_and_automatic_courseware_share_verified_copies_preserving_edits(self):
        data = "相关讲义".encode()
        file = replace(self.lms.courseware.return_value[0], size=len(data), modified="v1")
        self.lms.courseware.return_value = [file]
        item = DownloadableFile(file.id, file.name, "https://media2.szu.edu.cn/example", file.size,
                                "课件", "courseware", course_id=self.todo.course_id, modified=file.modified)
        http = MagicMock()
        http.get.return_value.status_code = 200
        http.get.return_value.headers = {}
        http.get.return_value.iter_content.return_value = [data]
        loader = Downloader(self.root, http, account=12)
        self.assertTrue(loader.download_file("课程", item, max_retries=1, progress=lambda *_: None)[0])
        # Windows may spell the same temp directory using an 8.3 alias.
        manual = self.root.resolve() / "课程" / "课件" / file.name
        self.assertEqual(self.flow._courseware(111), ([manual], []))
        self.lms.download.assert_not_called()
        edited = b"x" * len(data)
        manual.write_bytes(edited)
        paths, warnings = self.flow._courseware(111)
        self.assertFalse(warnings)
        self.assertEqual(manual.read_bytes(), edited)
        automatic = paths[0]
        self.assertEqual(automatic.read_bytes(), data)
        self.assertEqual(loader.status("课程", item), "downloaded")
        automatic.write_bytes(edited)
        restored = self.flow._courseware(111)[0][0]
        self.assertNotEqual(automatic, restored)
        self.assertEqual(automatic.read_bytes(), edited)
        self.assertEqual(restored.read_bytes(), data)
        self.assertEqual(self.flow._courseware(111), ([restored], []))
        self.assertEqual(self.lms.download.call_count, 2)
        self.assertEqual(loader.status("课程", item), "downloaded")
        self.assertIn("增量跳过", loader.download_file("课程", item, progress=lambda *_: None)[1])
        http.get.assert_called_once()

    def test_edits_to_assignment_are_preserved_beside_recovered_originals(self):
        self.flow.run("sync")
        prior = self.task
        self.act("generate", "第二稿")
        for edit in (b"x" * len("作业正文".encode()), b"annotation"):
            task = self.task
            path = Path(task["folder"]) / task["materials"][0]
            path.write_bytes(edit)
            self.flow.run("sync")
            self.assertEqual(self.task["status"], "generated")
            self.assertEqual(self.task["files"], task["files"])
            self.assertEqual(path.read_bytes(), edit)
            recovered = Path(task["folder"]) / self.task["materials"][0]
            self.assertEqual(recovered.read_bytes(), "作业正文".encode())
            self.flow.run("sync")
            self.assertEqual(self.task["materials"], [str(recovered.relative_to(task["folder"]))])
        self.act("restore", prior["version"])
        self.assertEqual(self.task["files"], prior["files"])
        self.assertEqual(self.task["status"], "generated")
        self.assertEqual(self.model.call_count, 2)
        self.submission.assert_not_called()

    def test_submit_current_version_exact_bytes_once(self):
        self.flow.live = True
        self.flow.run("sync")
        first = self.task
        self.answer["files"][0]["content"] = "# 第二版"
        self.act("generate", "请补充公式")
        self.assertIn("测量方法", self.prompt["context"])
        self.assertEqual(self.prompt["feedback"], "请补充公式")
        self.assertNotEqual(first["version"], self.task["version"])
        with self.assertRaises(ValueError):
            self.flow.run("submit", first["id"], first["version"])
        self.submission.assert_not_called()
        verified = (Path(self.task["folder"]) / self.task["files"][0]).read_bytes()
        self.act("submit")
        self.submission.return_value.submit.assert_called_once_with(self.todo, {"作业.docx": verified}, 12)
        self.assertEqual(self.task["status"], "submitted")
        self.assertEqual(self.task["receipt"], "123")
        self.flow.run("sync")
        with self.assertRaises(ValueError):
            self.act("submit")
        self.assertEqual(self.submission.return_value.submit.call_count, 1)

    def test_cannot_submit_changed_file_or_material(self):
        self.flow.live = True
        self.flow.run("sync")
        for group in ("files", "materials"):
            with self.subTest(group=group):
                task = self.task
                self.assertEqual(task["status"], "generated")
                p = Path(task["folder"]) / task[group][0]
                body = p.read_bytes()
                p.write_bytes(b"x" * len(body))
                self.act("submit")
                self.assertEqual(self.task["status"], "blocked")
                p.write_bytes(body)
                self.act("generate")
        self.submission.assert_not_called()

    def test_incomplete_model_result_and_stale_account(self):
        self.flow.live = True
        self.answer["complete"] = False
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "blocked")
        self.flow.run("sync")
        self.assertEqual(self.model.call_count, 1)
        with self.assertRaises(ValueError):
            self.act("submit")
        self.answer["complete"] = True
        self.act("generate", "补充实测数据")
        self.lms.account.return_value = 13
        with self.assertRaises(PermissionError):
            self.act("submit")
        self.submission.assert_not_called()

    def test_refresh_changed_requirements_and_archiving(self):
        self.flow.live = True
        self.flow.run("sync")
        first = self.task
        self.lms.todos.return_value = [replace(self.todo, description="有新要求")]
        with self.assertRaises(ValueError):
            self.act("submit")
        self.flow.run("sync")
        self.assertEqual(self.model.call_count, 2)
        self.assertNotEqual(first["version"], self.task["version"])
        self.lms.todos.side_effect = RuntimeError("连接失败")
        with self.assertRaises(RuntimeError):
            self.flow.run("sync")
        self.assertEqual(self.task["status"], "generated")
        self.lms.todos.side_effect = None
        self.lms.todos.return_value = []
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "inactive")
        self.submission.assert_not_called()

    def test_do_not_replace_existing_draft(self):
        self.flow.live = True
        self.flow.run("sync")
        self.lms.submissions.return_value = [{"is_draft": True}]
        self.act("submit")
        self.assertEqual(self.task["status"], "blocked")
        self.submission.assert_not_called()

    def test_explicit_delivery_rules_override_model_complete(self):
        self.flow.live = True
        for description in ["书面报告以纸质方式提交。", "提交格式为 PDF", "最终提交的是一个压缩包。"]:
            with self.subTest(description=description):
                self.lms.todos.return_value = [replace(self.todo, description=description)]
                self.flow.run("sync")
                self.assertEqual(self.task["status"], "blocked")
                self.assertTrue(self.task["preview"])
                with self.assertRaises(ValueError):
                    self.act("submit")
        self.answer["files"][0]["name"] = "学号_姓名.docx"
        self.lms.todos.return_value = [self.todo]
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "blocked")
        self.submission.assert_not_called()

    def test_lost_receipt_cannot_retry_after_restart(self):
        self.flow.live = True
        self.flow.run("sync")
        self.submission.return_value.submit.side_effect = requests.Timeout("https://example.com/?token=secret")
        self.act("submit")
        self.assertEqual(self.task["status"], "uncertain")
        self.assertNotIn("secret", self.task["message"])
        self.flow = HomeworkWorkflow(self.lms, 12, self.root, live=True)
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "uncertain")
        for action in ("generate", "submit"):
            with self.assertRaises(ValueError):
                self.act(action)
        self.assertEqual(self.submission.return_value.submit.call_count, 1)

    def test_interrupted_delivery_is_never_replayed(self):
        self.flow.live = True
        self.flow.run("sync")
        self.submission.return_value.submit.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.act("submit")
        self.assertEqual(self.task["status"], "submitting")
        self.flow = HomeworkWorkflow(self.lms, 12, self.root, live=True)
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "uncertain")
        self.assertEqual(self.submission.return_value.submit.call_count, 1)

    def test_unavailable_inputs_no_generation(self):
        self.lms.download.side_effect = RuntimeError("附件下载失败")
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "error")
        self.lms.download.side_effect = self.download
        for changed in (dict(kind="quiz"), dict(title="练习（不需要提交）"),
                        dict(due_at="2000-01-01T00:00:00Z"), dict(description="", attachments=())):
            self.lms.todos.return_value = [replace(self.todo, **changed)]
            self.flow.run("sync")
            self.assertEqual(self.task["status"], "blocked")
        self.model.assert_not_called()

    def test_isolated_state_and_cross_process_lock(self):
        self.flow.run("sync")
        another = HomeworkWorkflow(self.lms, 12, self.root, live=True)
        with self.flow.lock:
            with self.assertRaises(RuntimeError):
                another.run("submit", self.todo.id, self.task["version"])
        self.submission.assert_not_called()
        separate = HomeworkWorkflow(self.lms, 14, self.root)
        self.assertEqual(separate.read()["tasks"], {})

    def test_desktop_auto_preferences_persist(self):
        self.flow.run("sync")
        self.flow.run("auto_off")
        service = HomeworkService(requests.Session(), 12, directory=self.root)
        self.addCleanup(service.close)
        self.assertFalse(service.state()["auto"])
        self.assertFalse(service.state()["live"])
        self.assertEqual(service.state()["tasks"][0]["status"], "generated")
        self.assertFalse(service.action("live")["success"])
        service.close()
        self.assertFalse(service.action("submit")["success"])

    def test_selected_batch_never_expands_after_sync(self):
        other = replace(self.todo, activity_id=223)
        self.lms.todos.return_value = [self.todo, other]
        self.flow.run("sync", prepare=False)
        selection = {self.todo.id: self.task["version"]}
        for bad in (None, {}, [], [self.todo.id], {self.todo.id: "stale"}, {"no": "version"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.flow.run("prepare_selected", bad)
        self.lms.todos.return_value += [replace(other, activity_id=224)]
        self.flow.run("prepare_selected", selection)
        self.assertEqual(self.task["status"], "generated")
        self.assertEqual(self.model.call_count, 1)
        state = self.flow.read()["tasks"]
        self.assertEqual([state[k]["status"] for k in ("111-223", "111-224")], ["ready", "ready"])
        self.lms.todos.return_value = [self.todo, replace(other, description="教师刚刚更新内容")]
        with self.assertRaisesRegex(ValueError, "跳过"):
            self.flow.run("prepare_selected", {other.id: state[other.id]["version"]})
        self.assertEqual(self.model.call_count, 1)
        self.submission.assert_not_called()

    def test_deadline_only_change_does_not_spend_again(self):
        self.flow.live = True
        self.flow.run("sync")
        prior = self.task
        self.assertEqual(self.flow.read()["updates"], [])
        changed = replace(self.todo, due_at="2099-12-28T10:00:00Z", modified="new")
        self.lms.todos.return_value = [changed]
        self.flow.run("sync")
        task = self.task
        self.assertEqual(task["files"], prior["files"])
        self.assertEqual(task["status"], "generated")
        self.assertEqual(task["due_at"], changed.due_at)
        self.assertNotEqual(task["version"], prior["version"])
        with self.assertRaises(ValueError):
            self.flow.run("submit", task["id"], prior["version"])
        self.flow.run("sync")
        self.assertEqual([u["kind"] for u in self.flow.read()["updates"]], ["deadline"])
        self.model.assert_called_once()

    def test_change_events_deduplicated_and_failed_reads_do_not_erase_baseline(self):
        self.flow.run("sync", prepare=False)
        self.assertEqual(self.flow.read()["updates"], [])
        self.lms.courseware.side_effect = RuntimeError("offline")
        self.flow.run("sync", prepare=False)
        self.assertEqual(self.flow.read()["updates"], [])
        self.lms.courseware.side_effect = None
        self.lms.courseware.return_value = [
            replace(self.lms.courseware.return_value[0], modified="new"),
            Attachment(17, "新讲义.txt", 0, "", True)]
        self.lms.todos.return_value = [replace(self.todo, description="新要求", attachments=()),
                                       replace(self.todo, activity_id=223)]
        self.flow.run("sync", prepare=False)
        updates = self.flow.read()["updates"]
        self.assertCountEqual([u["kind"] for u in updates],
                              ["new", "description", "attachments", "courseware_added", "courseware_changed"])
        self.assertEqual(len({u["id"] for u in updates}), len(updates))
        self.assertEqual({u["course_id"] for u in updates}, {self.todo.course_id})
        self.assertEqual([u["task_id"] for u in updates if u["kind"] == "new"], ["111-223"])
        self.flow.run("sync", prepare=False)
        self.assertEqual(self.flow.read()["updates"], updates)
        self.lms.todos.return_value.pop()
        self.flow.run("sync", prepare=False)
        self.assertEqual(self.flow.read()["updates"][0]["kind"], "removed")
        self.assertEqual(self.flow.read()["tasks"]["111-223"]["status"], "inactive")
        self.model.assert_not_called()

    def test_failed_rework_keeps_preview_and_success_can_be_restored(self):
        self.flow.run("sync")
        prior = self.task
        self.model.side_effect = requests.Timeout("private URL")
        self.act("generate", "修改")
        for field in ("files", "version", "preview", "model", "status"):
            self.assertEqual(self.task[field], prior[field])
        self.assertIn("保留上一版", self.task["last_error"])
        self.assertNotIn("private", self.task["last_error"])
        self.model.side_effect = self.model_reply
        self.answer["files"][0]["content"] = "第二版"
        self.act("generate", "重做")
        self.assertFalse(self.task["last_error"])
        self.assertEqual(self.task["history"][0]["version"], prior["version"])
        recent = self.task
        self.act("restore", prior["version"])
        self.assertEqual(self.task["preview"], prior["preview"])
        self.assertEqual(self.task["files"], prior["files"])
        self.assertNotIn(self.task["version"], [prior["version"], recent["version"]])
        self.assertEqual(self.task["status"], "generated")
        self.assertEqual(self.model.call_count, 3)
        (Path(recent["folder"]) / recent["files"][0]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "已变化"):
            self.act("restore", recent["version"])
        self.submission.assert_not_called()

    def test_transient_attachment_failure_preserves_deliverable_across_sync(self):
        self.flow.live = True
        self.flow.run("sync")
        prior = self.task
        self.lms.download.side_effect = RuntimeError("offline")
        self.flow.run("sync")
        self.assertEqual(self.task["files"], prior["files"])
        self.assertTrue(self.task["sync_error"])
        with self.assertRaisesRegex(ValueError, "同步"):
            self.act("submit")
        self.lms.download.side_effect = self.download
        self.flow.run("sync")
        self.assertEqual(self.task["version"], prior["version"])
        self.assertFalse(self.task["last_error"])
        self.model.assert_called_once()

    def test_images_checked_before_text_request_until_deliberate_transcription(self):
        picture = Attachment(9, "正文图片_9.png", 0, "", True)
        self.lms.todos.return_value = [replace(self.todo, attachments=(picture,))]
        self.flow.run("sync")
        self.assertTrue(self.task["has_images"])
        self.assertEqual(self.task["status"], "blocked")
        self.assertIn("转录", self.task["message"])
        self.act("generate", "任意反馈不表示已核对")
        self.act("generate_text")
        self.model.assert_not_called()
        self.act("generate_text", "图中要求为 A、B 两组取均值")
        self.model.assert_called_once()
        self.assertIn("取均值", self.prompt["feedback"])
        self.assertEqual(self.task["status"], "generated")

    @patch("homework_materials._run", return_value=b"\x0c")
    def test_scanned_pdf_blocks_text_generation_until_confirmed_transcript(self, _):
        self.lms.todos.return_value = [replace(self.todo, attachments=(Attachment(9, "说明.PDF", 0, "", True),))]
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "blocked")
        self.assertIn("转录", self.task["message"])
        self.flow.run("sync")
        self.assertTrue(self.task["has_images"])
        self.act("generate", "请重试")
        self.model.assert_not_called()
        self.act("generate_text", "扫描件要求分析三组测量值")
        self.model.assert_called_once()
        self.assertIn("三组测量值", self.prompt["feedback"])
        self.assertEqual(self.task["status"], "generated")
        self.assertTrue(self.task["has_images"])

    def test_scanned_reference_with_same_name_does_not_block_readable_assignment(self):
        file = Attachment(9, "传感器实验.pdf", 0, "", True)
        self.lms.todos.return_value = [replace(self.todo, attachments=(file,))]
        self.lms.courseware.return_value = [replace(file, id=10)]

        def read(path, suffix):
            return "实验要求" if "资料" in path.parts else ""

        with patch("homework_materials._read", side_effect=read):
            self.flow.run("sync")
        self.assertEqual(self.task["status"], "generated")
        self.assertFalse(self.task["has_images"])
        self.assertTrue(any("OCR" in note for note in self.task["checks"]))
        self.model.assert_called_once()

    def _archive_submitted(self):
        self.flow.run("sync")
        self.act("generate", "改稿")
        row = dict(id=93, is_draft=False, submitted_at="2026-12-01")
        self.lms.submissions.return_value = [row]
        self.act("reconcile")
        self.lms.todos.return_value = []
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "submitted")
        self.flow = HomeworkWorkflow(self.lms, 12, self.root, live=True)
        self.lms.todos.return_value = [self.todo]
        self.lms.submissions.reset_mock()
        return row

    def test_reappearing_confirmed_submission_rechecks_once_then_keeps_history(self):
        row = self._archive_submitted()
        self.lms.submissions.return_value = [dict(row, id=91), row]
        prior = self.task
        self.flow.run("sync")
        self.flow.run("sync")
        self.lms.submissions.assert_called_once()
        self.assertEqual(self.task["status"], "submitted")
        self.assertEqual(self.task["receipt"], str(row["id"]))
        self.assertEqual(self.task["history"], prior["history"])
        self.assertEqual(self.model.call_count, 2)
        self.submission.assert_not_called()

    def test_reappearing_submission_with_no_receipt_never_generates_or_resubmits(self):
        row = self._archive_submitted()
        prior = self.task
        self.lms.submissions.return_value = []
        self.flow.run("sync")
        self.flow.run("sync")
        self.lms.submissions.assert_called_once()
        self.assertEqual(self.task["status"], "uncertain")
        self.assertEqual(self.task["platform_status"], "unverified")
        for field in ("history", "files", "preview", "receipt"):
            self.assertEqual(self.task[field], prior[field])
        with self.assertRaises(ValueError):
            self.act("submit")
        self.lms.submissions.return_value = [row]
        self.act("reconcile")
        self.assertEqual(self.task["status"], "submitted")
        self.assertEqual(self.model.call_count, 2)
        self.submission.assert_not_called()

    def test_returned_receipt_is_not_masked_by_an_older_official_record(self):
        row = self._archive_submitted()
        self.lms.submissions.return_value = [dict(row, id=91), dict(row, is_returned=True)]
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "uncertain")
        self.assertIn("退回", self.task["message"])
        self.assertEqual(self.task["receipt"], "93")
        self.assertEqual(self.model.call_count, 2)
        self.submission.assert_not_called()

    def test_reappearing_submission_retries_only_failed_reads(self):
        self._archive_submitted()
        self.lms.submissions.side_effect = requests.Timeout()
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "uncertain")
        self.assertEqual(self.task["receipt"], "93")
        self.lms.submissions.side_effect = None
        self.flow.run("sync")
        self.flow.run("sync")
        self.assertEqual(self.task["status"], "submitted")
        self.assertEqual(self.lms.submissions.call_count, 2)
        self.assertEqual(self.model.call_count, 2)
        self.submission.assert_not_called()

    def test_reconcile_uncertain_requires_matching_upload_ids(self):
        self.flow.live = True
        self.flow.run("sync")

        def interrupted(*args):
            self.submission.return_value.before_submit([19, 20])
            raise requests.Timeout()

        self.submission.return_value.submit.side_effect = interrupted
        self.act("submit")
        self.assertEqual(self.task["expected_uploads"], [19, 20])
        self.flow = HomeworkWorkflow(self.lms, 12, self.root, live=True)
        self.lms.todos.return_value = []
        self.flow.run("sync")
        self.act("reconcile")
        self.assertEqual(self.task["status"], "uncertain")
        self.lms.submissions.return_value = [{"is_draft": True}]
        self.act("reconcile")
        self.assertEqual(self.task["platform_status"], "draft")
        row = dict(id=912, is_draft=False, submitted_at="2026-12-01", uploads=[{"id": 19}])
        self.lms.submissions.return_value = [row]
        self.act("reconcile")
        self.assertEqual(self.task["status"], "uncertain")
        self.assertNotIn("receipt", self.task)
        row["uploads"].insert(0, {"id": "20"})
        self.act("reconcile")
        self.assertEqual(self.task["status"], "submitted")
        self.assertEqual(self.task["receipt"], "912")
        self.submission.return_value.submit.assert_called_once()
        self.model.assert_called_once()

    def test_reconcile_manually_submitted_task_never_writes(self):
        self.flow.run("sync", prepare=False)
        self.lms.todos.return_value = []
        self.flow.run("sync")
        self.act("reconcile")
        self.assertEqual(self.task["status"], "inactive")
        self.assertNotIn("receipt", self.task)
        self.lms.submissions.return_value = [{"id": 33, "is_draft": False, "submitted_at": "2027-01-01"}]
        self.act("reconcile")
        self.assertEqual(self.task["platform_status"], "submitted")
        self.assertIn("未比对", self.task["message"])
        self.assertEqual(self.task["receipt"], "33")
        self.submission.assert_not_called()
        self.model.assert_not_called()

    def test_explicit_format_sets(self):
        for requirement, names in [("只收纸质报告，无需在平台上传", ["a.docx"]),
                                   ("仅限 PDF", ["报告.pdf", "额外.py"]),
                                   ("提交格式为 PDF 或 DOCX", ["bad.py"]),
                                   ("必须提交 PDF 和 DOCX", ["a.pdf"])]:
            with self.subTest(requirement=requirement):
                self.assertTrue(delivery_issues(requirement, [Path(p) for p in names]))
        self.assertEqual(delivery_issues("提交格式为 PDF 或 DOCX", [Path("报告.docx")]), [])
        self.assertEqual(delivery_issues("必须提交 PDF 和 DOCX", [Path("报告.docx"), Path("报告.pdf")]), [])
