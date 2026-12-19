"""Desktop engine selection and cancellation. The CLI and the LMS are offline doubles."""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from homework_codex import Cancelled
from homework_lms import Assignment, HomeworkLMS
from homework_service import HomeworkService


class CodexServiceTest(unittest.TestCase):
    def setUp(self):
        gemini = patch("homework_service.homework_gemini.detect", return_value=(False, "offline"))
        gemini.start()
        self.addCleanup(gemini.stop)
        env = patch.dict(os.environ, {"CHANGKE_CODEX_MODEL": "", "CHANGKE_CODEX_EFFORT": ""})
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.lms = Mock(spec=HomeworkLMS)
        self.lms.account.return_value = 70
        self.lms.todos.return_value = []
        self.start_mock("homework_service.HomeworkLMS", self.lms)
        self.api = self.start_mock("homework_service.homework_ai.ai_model", "")
        self.detect = self.start_mock("homework_service.homework_codex.detect", (True, "已登录"))
        self.label = self.start_mock("homework_service.homework_codex.label", "Codex CLI")
        self.model = dict(id="class-test", name="演示模型", efforts=["low", "high"], default_effort="low")
        self.catalog = self.start_mock("homework_service.homework_models.catalog", ([self.model], "模拟目录"))
        self.service = self.open_service()
        self.flow = self.service.workflow

    def start_mock(self, target, returned):
        started = patch(target, return_value=returned)
        self.addCleanup(started.stop)
        return started.start()

    def open_service(self, account=70):
        service = HomeworkService(None, account, directory=self.directory)
        self.addCleanup(service.close)
        return service

    def idle(self):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            state = self.service.state()
            if not state["busy"]:
                return state
            time.sleep(.005)
        self.fail("desktop worker did not stop")

    def act(self, name, *args):
        result = self.service.action(name, *args)
        self.assertTrue(result["success"], result)
        state = self.idle()
        self.assertFalse(state["error"], state["error"])
        return state

    def test_model_catalog_is_cached_and_selection_persists_per_account(self):
        state = self.service.state()
        self.assertEqual(state["codex_models"], [self.model])
        self.assertEqual(state["codex_models_note"], "模拟目录")
        self.assertEqual((state["codex_model"], state["codex_effort"]), ("", ""))
        self.label.assert_called_with("", "")
        with patch.object(self.flow, "run", wraps=self.flow.run) as run:
            state = self.act("codex_settings", "class-test", "high", "")
            run.assert_called_once_with("codex_settings", "class-test", "high")
        self.assertEqual((state["codex_model"], state["codex_effort"]), ("class-test", "high"))
        self.label.assert_called_with("class-test", "high")
        self.catalog.assert_called_once()
        self.assertEqual(self.open_service().state()["codex_effort"], "high")
        self.assertEqual(self.open_service(71).state()["codex_model"], "")
        self.lms.todos.assert_not_called()

    def test_invalid_model_or_effort_rejected_before_worker_starts(self):
        with patch.object(self.flow, "run") as run:
            for model, effort in (("unknown", ""), ("class-test", "invalid"), ("", "high"), (None, "")):
                with self.subTest(model=model, effort=effort):
                    result = self.service.action("codex_settings", model, effort, "")
                    self.assertFalse(result["success"])
                    self.assertTrue(result["error"])
                    self.assertFalse(self.service.state()["busy"])
            run.assert_not_called()

    def test_stale_effort_disables_codex_generation_until_reselected(self):
        self.act("codex_settings", "class-test", "high")
        self.act("auto_generate_on")
        self.catalog.return_value = [dict(self.model, efforts=["low"])], ""
        state = self.act("detect")
        self.assertEqual(self.catalog.call_count, 2)
        self.assertTrue(state["codex_ready"])
        self.assertFalse(state["ai_ready"])
        self.assertIn("重新选择", state["codex_models_note"])
        with patch.object(self.flow, "run") as run:
            for action in ("generate", "prepare", "auto_generate_on"):
                self.assertFalse(self.service.action(action)["success"])
            self.act("sync")
            run.assert_called_once_with("sync", prepare=False, engine="codex")
        self.assertTrue(self.act("codex_settings", "class-test", "low")["ai_ready"])

    def test_catalog_failure_allows_default_and_does_not_leak_cli_output(self):
        self.catalog.side_effect = RuntimeError("private-output")
        state = self.act("detect")
        self.assertEqual(state["codex_models"], [])
        self.assertNotIn("private-output", state["codex_models_note"])
        self.assertTrue(state["ai_ready"])
        self.assertTrue(self.act("codex_settings", "", "")["ai_ready"])
        self.lms.todos.assert_not_called()

    def test_cli_is_available_without_unattended_generation(self):
        state = self.service.state()
        self.assertEqual(state["engine"], "codex")
        self.assertTrue(state["ai_ready"])
        self.assertFalse(state["auto_generate"])
        with patch.object(self.flow, "run") as run:
            self.act("sync")
            self.act("prepare")
            self.assertEqual(run.call_args_list, [
                call("sync", prepare=False, engine="codex"),
                call("sync", prepare=True, engine="codex"),
            ])
        self.assertFalse(self.service.state()["auto_generate"])
        self.detect.assert_called_once()
        self.assertFalse(self.service.action("cancel")["success"])

    def test_cached_detection_can_be_refreshed_and_never_auto_falls_back(self):
        self.act("engine_codex")
        self.api.return_value = "existing-api"
        self.detect.return_value = False, "请登录"
        state = self.act("detect")
        self.assertEqual(state["engine"], "codex")
        self.assertTrue(state["api_ready"])
        self.assertFalse(state["ai_ready"])
        self.assertEqual(state["codex_status"], "请登录")
        for action in ("prepare", "generate", "auto_generate_on"):
            self.assertFalse(self.service.action(action)["success"])
        self.assertEqual(self.detect.call_count, 2)
        self.detect.return_value = True, "已登录"
        self.assertTrue(self.act("detect")["ai_ready"])
        self.assertEqual(self.detect.call_count, 3)
        self.lms.todos.assert_not_called()

    def test_engine_choice_and_auto_generation_are_account_specific(self):
        self.api.return_value = "existing-api"
        self.assertEqual(self.service.state()["engine"], "api")
        self.assertFalse(self.service.state()["auto_generate"])
        state = self.act("engine_codex")
        self.assertFalse(state["auto_generate"])
        self.lms.todos.assert_not_called()
        state = self.act("auto_generate_on")
        self.lms.todos.assert_called_once()
        self.assertTrue(state["auto_generate"])
        restored = self.open_service().state()
        self.assertEqual(restored["engine"], "codex")
        self.assertTrue(restored["auto_generate"])
        self.assertEqual(self.open_service(71).state()["engine"], "api")
        self.assertFalse(self.open_service(71).state()["auto_generate"])
        self.assertFalse(self.act("engine_api")["auto_generate"])
        self.assertFalse(self.act("engine_off")["ai_ready"])
        self.assertFalse(self.service.action("prepare")["success"])
        self.assertTrue(self.act("sync")["auto"])
        self.assertEqual(self.lms.todos.call_count, 2)

    def test_cancel_visible_only_during_generation_and_cleared_before_next_run(self):
        started = threading.Event()
        self.lms.todos.return_value = [Assignment(10, i, "模拟课程", "示例实验", "homework", "", "报告")
                                       for i in (20, 21)]
        self.lms.detail.side_effect = lambda task: task
        self.lms.courseware.return_value = []

        def wait(*, progress, cancel, **kwargs):
            progress("已执行 3 条命令")
            started.set()
            if cancel.wait(3):
                raise Cancelled()
            raise RuntimeError("取消超时")

        with patch("homework_workflow.homework_codex.generate", side_effect=wait) as generate:
            self.assertTrue(self.service.action("auto_generate_on")["success"])
            self.assertTrue(started.wait(2))
            state = self.service.state()
            self.assertTrue(state["auto_generate"])
            self.assertTrue(state["can_cancel"])
            self.assertEqual(state["running_id"], "10-20")
            self.assertEqual(state["queue_index"], 1)
            self.assertEqual(state["queue_total"], 2)
            self.assertEqual(state["progress"], "已执行 3 条命令")
            for blocked in ("engine_api", "generate", "submit", "sync", "codex_settings"):
                self.assertFalse(self.service.action(blocked)["success"])
            self.assertTrue(self.service.action("cancel")["success"])
            self.assertFalse(self.idle()["can_cancel"])
            generate.assert_called_once()
            self.assertFalse(self.open_service().state()["auto_generate"])
            self.assertEqual([t["status"] for t in self.service.state()["tasks"]], ["ready", "ready"])
        with patch.object(self.flow, "run") as run:
            self.assertTrue(self.service.action("generate", "10-20", "abc", "补充运行记录")["success"])
            state = self.idle()
            self.assertFalse(self.flow.cancel.is_set())
            self.assertEqual(state["running_id"], "")
            run.assert_called_once_with("generate", "10-20", "abc", "补充运行记录", engine="codex")

    def test_close_stops_generation_and_excludes_future_actions(self):
        started = threading.Event()

        def run(*args, **kwargs):
            started.set()
            self.flow.cancel.wait(3)

        with patch.object(self.flow, "run", side_effect=run):
            self.assertTrue(self.service.action("generate", "10-20", "abc")["success"])
            self.assertTrue(started.wait(2))
            self.service.close()
            self.assertTrue(self.flow.cancel.is_set())
            self.assertFalse(self.service.state()["busy"])
            self.assertFalse(self.service.action("sync")["success"])

    def test_only_explicit_live_submission_starts_a_non_cancellable_worker(self):
        started, release = threading.Event(), threading.Event()
        data = self.flow.read()
        data["tasks"]["10-20"] = dict(id="10-20", kind="homework", version="abc",
                                     status="generated", can_generate=True, materials=[], description="", due_at="")

        def run(*args, **kwargs):
            started.set()
            release.wait(3)

        with patch.object(self.flow, "read", return_value=data), patch.object(self.flow, "run", side_effect=run) as job:
            self.assertFalse(self.service.action("submit", "10-20", "abc")["success"])
            job.assert_not_called()
            self.flow.live = True
            self.assertFalse(self.service.action("submit", "10-20", "old")["success"])
            job.assert_not_called()
            self.assertTrue(self.service.action("submit", "10-20", "abc")["success"])
            self.assertTrue(started.wait(2))
            try:
                job.assert_called_once_with("submit", "10-20", "abc", "", engine="codex")
                self.assertFalse(self.service.state()["can_cancel"])
                self.assertFalse(self.service.action("cancel")["success"])
                self.assertFalse(self.flow.cancel.is_set())
            finally:
                release.set()
                self.idle()
