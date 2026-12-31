"""Synthetic cross-engine state transitions. No login, inference, container, or LMS writes."""
import json
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import homework_engines
from homework_evidence import run_record
from homework_lms import Assignment, HomeworkLMS, Attachment
from homework_service import HomeworkService
from homework_workflow import HomeworkWorkflow
from homework_preferences import effective


def report(name="实验报告.txt"):
    return json.dumps(dict(files=[dict(name=name, content="数值为 5")], complete=True, checks=[]))


def execution(ok=True):
    return dict(attempted=True, ok=ok, exit_code=0 if ok else 1,
                stdout="5" if ok else "", error="" if ok else "IndexError", artifacts={})


class Pipeline(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name).resolve()
        self.lms = Mock(spec=HomeworkLMS)
        self.lms.account.return_value = 71
        self.lms.courseware.return_value = []
        self.lms.detail.side_effect = lambda item: item
        self.lms.todos.return_value = [
            Assignment(2, i, "课程", "统计实验", "homework", "", "计算平均值",
                       (Attachment(i, "measure.csv", 0, "", True),)) for i in (1, 2, 3)]
        self.lms.download.side_effect = self.fetch
        self.patch(patch.dict(os.environ, dict(CHANGKE_AI_MODEL="mock-v1", CHANGKE_AI_KEY="dummy-key",
                                                CHANGKE_AI_BASE_URL="http://localhost:8888/v1",
                                                CHANGKE_LAB_IMAGE="student:1"), clear=True))
        self.patch(patch("requests.Session.send", side_effect=AssertionError("network disabled")))
        self.patch(patch("homework_service.HomeworkLMS", return_value=self.lms))
        self.patch(patch("homework_codex.detect", return_value=(True, "ok")))
        self.patch(patch("homework_models.catalog", return_value=([], "")))
        self.patch(patch("homework_gemini.detect", return_value=(True, "ok")))
        self.api = self.patch(patch("homework_ai._chat", return_value=report()))
        self.run_lab = self.patch(patch("homework_ai.run_lab", return_value=execution()))
        self.flow = HomeworkWorkflow(self.lms, 71, self.root)
        self.flow.run("sync", prepare=False)

    def patch(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    @staticmethod
    def fetch(file, parent):
        parent.mkdir(parents=True, exist_ok=True)
        path = parent / file.name
        if not path.exists():
            path.write_bytes(b"2\n8\n")
        return path

    def task(self, key="2-1"):
        return self.flow.read()["tasks"][key]

    def job(self):
        rows = self.flow.jobs.public(self.flow.read()["tasks"])
        return next(r for r in rows if r["id"] == "2-1")

    def act(self, action, feedback=""):
        self.flow.run(action, "2-1", self.task()["version"], feedback,
                      engine="off" if action in ("resume", "reuse") else "api")

    def service(self):
        service = HomeworkService(None, 71, directory=self.root)
        self.addCleanup(service.close)
        return service

    def idle(self, service):
        worker = service._worker
        if worker:
            worker.join(5)
        state = service.state()
        self.assertFalse(state["busy"])
        self.assertFalse(state["error"], state["error"])
        return state

    def test_resume_reuse_original_profile_and_independent_output(self):
        self.flow.run("api_settings", "class/v1", "high")
        self.api.side_effect = [json.dumps({"python": "print(5)"}), RuntimeError("offline"), report(), report()]
        self.act("generate")
        self.assertEqual((self.job()["stage"], self.job()["status"]), ("生成交付", "failed"))
        self.assertTrue(self.job()["can_reuse"])
        self.assertEqual(self.job()["inputs"][0]["size"], 4)
        self.assertEqual(self.job()["runs"][0]["output"], "5")
        self.assertIn("measure.csv", self.run_lab.call_args.args[1])
        self.assertNotIn("dummy-key", self.flow.jobs.index.read_text(encoding="utf-8"))
        self.assertNotIn("print(5)", self.flow.jobs.index.read_text(encoding="utf-8"))
        self.flow = HomeworkWorkflow(self.lms, 71, self.root)
        self.flow.run("api_settings", "other", "low")
        self.act("resume")
        self.assertEqual(self.task()["status"], "generated")
        first = self.task()["files"]
        self.act("reuse", "增加分析")
        self.assertEqual(self.job()["status"], "done")
        self.assertEqual(self.job()["attempt"], 3)
        self.assertEqual(self.task()["history"][0]["files"], first)
        self.assertIn("增加分析", self.api.call_args.kwargs["task"]["feedback"])
        self.assertEqual(self.api.call_args.kwargs["task"]["experiment"]["stdout"], "5")
        for call in self.api.call_args_list:
            self.assertEqual((call.kwargs["model"], call.kwargs["effort"]), ("class/v1", "high"))
        self.run_lab.assert_called_once()
        self.lms.submissions.assert_not_called()

    def test_prompt_change_blocks_mixed_resume_but_allows_verified_experiment_rewrite(self):
        service = self.service()
        settings = service.skill_change(service.skills()["revision"], "prompt", {"prompt": "第一份偏好"})
        self.api.side_effect = [json.dumps({"python": "print(5)"}), RuntimeError("offline"), report()]
        self.act("generate")
        self.assertIn("第一份偏好", self.api.call_args_list[0].kwargs["system"])
        self.assertTrue(self.job()["can_reuse"])
        service.skill_change(settings["revision"], "prompt", {"prompt": "第二份偏好"})
        with self.assertRaisesRegex(ValueError, "总提示词"):
            self.act("resume")
        self.assertEqual(self.api.call_count, 2)
        self.act("reuse")
        self.assertIn("第二份偏好", self.api.call_args.kwargs["system"])
        self.assertNotIn("第一份偏好", self.api.call_args.kwargs["system"])
        self.assertEqual(self.job()["status"], "done")
        self.run_lab.assert_called_once()

    def test_no_reuse_after_evidence_tampering_or_different_recipient(self):
        self.api.side_effect = [json.dumps({"python": "print(5)"}), report()]
        self.act("generate")
        self.assertTrue(self.job()["can_reuse"])
        original = self.task()["files"]
        with patch.dict(os.environ, CHANGKE_AI_BASE_URL="http://localhost:8889/v1"):
            with self.assertRaisesRegex(ValueError, "地址"):
                self.act("reuse")
        row = self.flow.jobs.read()["2-1"]
        path = self.flow.root / ".experiments" / row["uid"] / (row["experiment"] + ".json")
        path.write_text("{}", encoding="utf-8")
        self.act("reuse")
        self.assertIn("修改", self.task()["last_error"])
        self.assertEqual(self.task()["files"], original)
        self.assertEqual(self.api.call_count, 2)
        self.run_lab.assert_called_once()

    def test_reject_stale_revision_and_edited_input(self):
        self.api.side_effect = [json.dumps({"python": "print(5)"}), report()]
        self.act("generate")
        path = self.flow.root / "2-1" / self.task()["materials"][0]
        path.write_bytes(b"1\n9\n")
        self.act("reuse")
        self.assertEqual(self.api.call_count, 2)
        self.run_lab.assert_called_once()
        self.assertNotEqual(self.job()["status"], "done")
        self.act("task_ai", '{"engine":"api","model":"other"}')
        self.assertEqual(self.job()["status"], "stale")
        with self.assertRaises(ValueError):
            self.act("resume")

    def test_pause_and_dequeue_while_worker_is_waiting_for_model(self):
        service = self.service()
        started, release = threading.Event(), threading.Event()
        def wait(**kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return report()
        self.api.side_effect = wait
        def action(kind, key):
            result = service.action(kind, key, self.task(key)["version"])
            self.assertTrue(result["success"], result)
        try:
            action("enqueue", "2-1")
            self.assertTrue(started.wait(3))
            action("enqueue", "2-2")
            action("enqueue", "2-3")
            self.assertFalse(service.action("enqueue", "2-2", self.task("2-2")["version"])["success"])
            self.assertEqual([r["status"] for r in service.state()["jobs"]], ["running", "queued", "queued"])
            action("dequeue", "2-2")
        finally:
            release.set()
        state = self.idle(service)
        self.assertEqual([r["status"] for r in state["jobs"]], ["done", "done"])
        self.assertEqual(self.task("2-2")["status"], "ready")
        self.assertEqual(self.task("2-3")["status"], "generated")
        self.assertEqual(self.api.call_count, 2)
        self.lms.submissions.assert_not_called()

    def test_restart_pauses_unfinished_batch_and_timer_does_not_retry(self):
        self.api.side_effect = SystemExit
        with self.assertRaises(SystemExit):
            self.flow.run("sync")
        service = self.service()
        self.assertEqual([r["status"] for r in service.state()["jobs"]], ["paused"] * 3)
        self.flow.run("auto_generate_on", engine="api")
        self.flow.run("auto_sync", engine="api")
        self.api.assert_called_once()
        self.api.side_effect = None
        self.act("resume")
        self.assertEqual(self.task()["status"], "generated")

    def test_engine_selection_and_step_specific_skills(self):
        service = self.service()
        self.assertTrue(service.action("api_settings", "local/demo", "medium")["success"])
        settings = self.idle(service)
        self.assertFalse(settings["smart_routing"])
        task = dict(self.task(), title="程序设计与多文件项目")
        self.assertEqual(effective(task, settings)["engine"], "api")
        for name, setting in [
                ("routing", dict(enabled=True, engines=["codex", "gemini"])),
                ("lab_config", dict(image="student:1", repairs=1)),
                ("vision", dict(ocr=False, gemini=True, api=False))]:
            self.assertTrue(service.action(name, "", "", json.dumps(setting))["success"])
            settings = self.idle(service)
        self.assertEqual(effective(task, settings)["engine"], "codex")
        self.assertEqual(effective(dict(task, ai_override={"engine":"api"}), settings)["model"], "local/demo")
        self.assertEqual(effective(dict(task, title="插画", has_images=True),
                                   dict(settings, route_engines=["gemini"]))["vision"], "native")
        self.assertFalse(service.action("routing", "", "", '{"enabled":true,"engines":[]}')["success"])
        self.assertFalse(service.action("lab_config", "", "", '{"image":"-v /","repairs":3}')["success"])
        self.assertFalse(service.action("api_settings", "https://localhost", "huge")["success"])
        self.api.side_effect = [json.dumps({"python": "print(1)"}), json.dumps({"python": "print(5)"}), report()]
        self.run_lab.side_effect = [execution(False), execution()]
        self.act("generate")
        prompts = [call.kwargs["system"] for call in self.api.call_args_list]
        self.assertEqual(["高分实验报告撰写与排版" in s for s in prompts], [False, False, True])
        self.assertIn("修复", prompts[1])
        self.assertTrue(self.job()["can_reuse"])

    def test_codex_sandbox_repair_and_reuse_keeps_verified_sources(self):
        self.flow.run("lab_config", feedback='{"image":"","repairs":1}')
        responses = iter([False, True, None])
        def codex(work, schema, prompt, progress, cancel, model, effort):
            ok = next(responses)
            item = dict(name="main.py", source="main.py", format="text")
            if ok is None:
                self.assertIn("严禁重新执行", prompt)
                self.assertEqual((work / "result/main.py").read_text(), "print(5)")
                (work / "result/report.md").write_text("5", encoding="utf-8")
                return dict(complete=True, files=[dict(name="report.docx", source="report.md", format="report")],
                            checks=["ok"], zip="", runs=[])
            (work / "result/main.py").write_bytes(b"print(5)" if ok else b"print(1)")
            check = run_record("codex", "check", "python", "5" if ok else "failed", int(not ok))
            return dict(complete=ok, files=[item], checks=["ok"], zip="", runs=[check])
        with patch("homework_codex._run", side_effect=codex) as invoke:
            self.flow.run("generate", "2-1", self.task()["version"], engine="codex")
            self.assertEqual(self.task()["status"], "generated", self.task()["message"])
            self.assertTrue(self.job()["can_reuse"])
            self.act("reuse")
            self.assertEqual(invoke.call_count, 3)
            for call in invoke.call_args_list:
                self.assertIn("高分实验报告撰写与排版", call.args[2])
            self.assertEqual([Path(n).name for n in self.task()["files"]], ["main.py", "report.docx"])
            self.assertEqual([r["verified"] for r in self.job()["runs"]], [False, True])
            self.api.assert_not_called()

    def test_write_failure_retries_only_local_render(self):
        self.api.side_effect = [json.dumps({"python": "print(5)"}), report()]
        with patch("homework_ai._render", side_effect=OSError("no space")):
            self.act("generate")
        self.assertEqual(self.job()["stage"], "排版检查")
        self.assertTrue(self.job()["resumable"])
        self.act("resume")
        self.assertEqual(self.task()["status"], "generated", self.task()["message"])
        self.assertEqual(self.api.call_count, 2)
        self.run_lab.assert_called_once()

    def test_resume_after_cli_termination_without_opening_desktop(self):
        self.api.side_effect = [json.dumps({"python": "print(5)"}), SystemExit, report()]
        with self.assertRaises(SystemExit):
            self.act("generate")
        self.assertEqual(self.job()["status"], "running")
        self.flow = HomeworkWorkflow(self.lms, 71, self.root)
        self.act("resume")
        self.assertEqual(self.task()["status"], "generated")
        self.run_lab.assert_called_once()

    def test_revision_reuse_keeps_the_original_selected_inputs(self):
        self.api.side_effect = [report("分析.txt"), json.dumps({"python": "print(5)"}), report("新稿.txt"), report()]
        self.act("generate")
        original = self.flow.root / "2-1" / self.task()["files"][0]
        original.write_text("personal edits", encoding="utf-8")
        self.act("revise", json.dumps({"indices": [0], "feedback": "增加实验"}))
        self.assertEqual(self.task()["status"], "generated")
        self.act("reuse", "修改标题")
        self.assertEqual(self.job()["status"], "done", self.job()["message"])
        self.assertIn("分析.txt", self.api.call_args.kwargs["task"]["context"])
        self.assertIn("personal edits", self.api.call_args.kwargs["task"]["context"])
        self.run_lab.assert_called_once()

    def test_unavailable_runtime_resume_does_not_replan(self):
        self.api.side_effect = [json.dumps({"python": "print(5)"}), report()]
        self.run_lab.side_effect = [dict(execution(False), attempted=False, exit_code=None), execution()]
        self.act("generate")
        self.assertFalse(self.job()["can_reuse"])
        self.api.assert_called_once()  # No paid report request before the runtime starts.
        self.act("resume")
        self.assertEqual(self.job()["status"], "done")
        self.assertEqual(self.run_lab.call_count, 2)
        self.assertEqual(self.api.call_count, 2)

    def test_only_one_provider_required_for_the_entire_project(self):
        self.flow.run("lab_config", feedback='{"image":"student:1","repairs":1}')
        for engine, key in (("deepseek", "2-1"), ("gemini", "2-2"), ("antigravity", "2-3")):
            with self.subTest(engine=engine):
                model = homework_engines.catalog(engine)[0][0]["id"]
                self.flow.run(engine + "_settings", model, "low")
                project = dict(command="python", entry="main.py",
                               files={"main.py": "from calc import mean\nprint(mean())", "calc.py": "def mean(): return 5"})
                first = dict(project, files={**project["files"], "calc.py": "bad"})
                files = [{"name": n, "source": n} for n in project["files"]]
                answer = json.dumps(dict(complete=True, files=files, checks=[], zip="工程.zip"))
                replies = [json.dumps(dict(project=v)) for v in (first, project)] + [answer, answer]
                with patch(f"homework_{engine}.ask", side_effect=replies) as provider, \
                        patch("homework_ai.run_project", side_effect=[execution(False), execution()]) as runner, \
                        patch("homework_codex.generate", side_effect=AssertionError("wrong provider")):
                    self.flow.run("generate", key, self.task(key)["version"], engine=engine)
                    self.assertEqual(self.task(key)["status"], "generated", self.task(key)["message"])
                    self.flow.run("reuse", key, self.task(key)["version"], engine="off")
                    self.assertEqual(self.task(key)["status"], "generated")
                    self.assertFalse(self.task(key)["last_error"])
                    self.assertEqual(runner.call_count, 2)
                    self.assertEqual(provider.call_count, 4)
                    for call in provider.call_args_list:
                        self.assertEqual((call.kwargs["model"], call.kwargs["effort"]), (model, "low"))
        self.api.assert_not_called()

    def test_routing_ignores_invalid_setting_and_never_switches_after_request(self):
        service = self.service()
        settings = service.state()
        settings.update(engine="gemini", smart_routing=True, route_engines=["gemini", "api"], gemini_model="retired")
        self.assertEqual(effective(self.task(), settings)["engine"], "api")
        self.assertTrue(service.action("routing", "", "", '{"enabled":true,"engines":["api","gemini"]}')["success"])
        self.assertTrue(self.idle(service)["route_ready"])
        self.api.side_effect = RuntimeError("offline")
        with patch("homework_gemini.ask") as other:
            self.assertTrue(service.action("generate", "2-1", self.task()["version"])["success"])
            self.idle(service)
            self.assertEqual(self.job()["status"], "failed")
            other.assert_not_called()

    def test_queue_never_uses_a_linked_lock_file(self):
        sentinel = self.root / "other"
        sentinel.write_bytes(b"private data")
        try:
            (self.flow.root / ".jobs.lock").symlink_to(sentinel)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ValueError):
            self.act("generate")
        self.assertEqual(sentinel.read_bytes(), b"private data")
        self.api.assert_not_called()

    def test_auto_sync_preserves_verified_experiment_across_outages_and_deadline_changes(self):
        item = self.lms.todos.return_value[0]
        self.lms.todos.return_value = [item]
        self.flow.run("auto_generate_on", engine="api")
        self.api.side_effect = [json.dumps({"python": "print(5)"}), RuntimeError("offline"), report()]
        self.flow.run("auto_sync", engine="api")
        first = self.task()["version"]
        self.assertEqual(self.job()["status"], "failed")
        for operation in (self.lms.download, self.lms.detail):
            previous = operation.side_effect
            operation.side_effect = OSError("offline")
            self.flow.run("auto_sync", engine="api")
            self.assertTrue(self.task()["sync_error"])
            operation.side_effect = previous
            self.flow.run("auto_sync", engine="api")
            self.assertEqual(self.task()["version"], first)
            self.assertFalse(self.task().get("sync_error"))
            self.assertTrue(self.job()["can_reuse"])
        self.lms.todos.return_value = [replace(item, due_at="2099-12-25T12:00:00Z")]
        self.flow.run("auto_sync", engine="api")
        self.assertNotEqual(first, self.task()["version"])
        self.assertEqual(self.api.call_count, 2)
        self.assertTrue(self.job()["resumable"])
        self.act("resume")
        self.assertEqual(self.job()["status"], "done")
        self.assertEqual(self.api.call_count, 3)
        self.run_lab.assert_called_once()
