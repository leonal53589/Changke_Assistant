"""No real credentials, network, providers or course files are used here."""
from contextlib import redirect_stdout, redirect_stderr
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import requests

import main


SECRET = "private-fixture-sentinel"
KEY = "12-34"


class JobCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.root = self.directory / "待办作业" / "7"
        self.root.mkdir(parents=True)
        self.task = dict(id=KEY, kind="homework", title=SECRET, course=SECRET, version="version",
                         message=SECRET, status="generated", can_generate=True, personal=[SECRET])
        self.tasks = {KEY: self.task}
        self.job = dict(id=KEY, version="version", label=SECRET, status="paused", stage="执行实验",
                        message=SECRET, updated_at=SECRET, attempt=2, verified="stored",
                        inputs=[dict(name=SECRET)], runs=[dict(output=SECRET)])
        self.jobs = {KEY: self.job}
        self.save()
        login = patch("main.get_authenticated_session", side_effect=AssertionError("no real login"))
        self.login = login.start()
        self.addCleanup(login.stop)

    def save(self):
        (self.root / ".tasks.json").write_text(json.dumps(dict(tasks=self.tasks)), encoding="utf-8")
        (self.root / ".jobs.json").write_text(json.dumps(self.jobs), encoding="utf-8")

    def invoke(self, *args, code=0):
        command = ["main.py", "--dir", str(self.directory), "--json", *args]
        with patch.object(sys, "argv", command), redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err:
            if code:
                with self.assertRaises(SystemExit) as result:
                    main.main()
                self.assertEqual(result.exception.code, code)
            else:
                main.main()
        self.assertEqual(err.getvalue(), "")
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        data = json.loads(lines[0])
        self.assertIs(data["ok"], code == 0)
        self.assertNotIn(SECRET, repr(data))
        self.assertNotIn(self.directory.name, repr(data))
        return data

    def test_status_is_read_only_with_private_fields_removed(self):
        self.tasks["12-35"] = dict(self.task, id="12-35", status="inactive")
        self.save()
        old = {p: p.read_bytes() for p in self.root.iterdir()}
        result = self.invoke("--status", KEY)
        self.assertEqual(result, dict(ok=True, action="status", tasks=[
            dict(id=KEY, type="homework", status="generated", stage="执行实验", job_status="paused",
                 attempt=2, resumable=True, can_reuse=True)]))
        self.assertEqual(len(self.invoke("--status")["tasks"]), 2)
        self.assertEqual(old, {p: p.read_bytes() for p in self.root.iterdir()})
        self.login.assert_not_called()

    def test_status_redacts_unexpected_values_and_outdated_jobs(self):
        self.task.update(kind=SECRET, status=SECRET, version="new")
        self.job.update(stage=SECRET, attempt=SECRET)
        self.save()
        result = self.invoke("--status")["tasks"][0]
        self.assertEqual(result["job_status"], "stale")
        self.assertIsNone(result["stage"])
        self.assertFalse(result["resumable"])
        self.assertFalse(result["can_reuse"])

    def test_multiple_accounts_and_missing_task_or_account_never_guess(self):
        (self.root.parent / "8").mkdir()
        self.assertEqual(self.invoke("--status", code=1)["error"], "account_required")
        self.assertEqual(len(self.invoke("--status", "--account", "7")["tasks"]), 1)
        self.assertEqual(self.invoke("--account", "7", "--status", "12-99", code=1)["error"], "task_not_found")
        self.assertEqual(self.invoke("--status", "--account", "9", code=1)["error"], "index_not_found")
        self.assertFalse((self.root.parent / "9").exists())
        self.login.assert_not_called()

    def test_status_does_not_initialize_app_data_or_missing_downloads(self):
        missing, config = self.directory / "no-files", self.directory / "no-data"
        env = dict(os.environ, CHANGKE_DOWNLOAD_DIR=str(missing), CHANGKE_DATA_DIR=str(config))
        result = subprocess.run([sys.executable, "-B", main.__file__, "--status", "--json"],
                                env=env, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["error"], "index_not_found")
        self.assertFalse(missing.exists())
        self.assertFalse(config.exists())

    def test_status_rejects_linked_or_corrupt_index(self):
        index = self.root / ".tasks.json"
        index.write_text(SECRET, encoding="utf-8")
        self.assertEqual(self.invoke("--status", code=1)["error"], "invalid_index")
        self.save()
        index.rename(self.directory / "original")
        try:
            index.symlink_to(self.directory / "original")
        except OSError:
            self.skipTest("symlinks not available")
        self.assertEqual(self.invoke("--status", code=1)["error"], "invalid_index")

    def test_invalid_arguments_never_start_workers_or_echo_values(self):
        for args in (("--status", "--account", "../" + SECRET), ("--status", "--relogin"),
                     ("--resume", KEY, "--engine", "codex"), ("--resume", KEY, "--feedback", SECRET),
                     ("--reuse", KEY, "--model", SECRET), ("--reuse", KEY, "--effort", "low"),
                     ("--generate", SECRET), ("--todos", "--account", "7"), ("--prepare", "--all")):
            self.assertEqual(self.invoke(*args, code=2)["error"], "invalid_arguments")
        self.login.assert_not_called()

    def flow(self):
        self.jobs.clear()
        self.save()
        self.login.side_effect = None
        flow = Mock(root=self.root, group="current", state=dict(engine="off", tasks=self.tasks))
        flow.jobs.read.return_value = self.jobs

        def run(*args, **kwargs):
            print(SECRET)
            print(SECRET, file=sys.stderr)

        flow.run.side_effect = run
        for p in (patch("homework_lms.HomeworkLMS"), patch("homework_workflow.HomeworkWorkflow", return_value=flow)):
            p.start()
            self.addCleanup(p.stop)
        return flow

    def test_resume_and_reuse_keep_original_provider_and_version(self):
        flow = self.flow()
        for action, args in (("resume", []), ("reuse", ["--feedback", SECRET])):
            info = self.invoke("--" + action, KEY, *args)
            self.assertEqual(info["action"], action)
            self.assertEqual(len(info["tasks"]), 1)
            flow.run.assert_called_once_with(action, KEY, "version", SECRET if args else "", engine="off")
            flow.run.reset_mock()

    def test_cli_smart_routing_detects_only_permitted_engines(self):
        from homework_preferences import effective
        flow = self.flow()
        flow.state.update(engine="codex", smart_routing=True, route_engines=["api"],
                          api_model="vendor/chat", api_effort="low")
        with patch("homework_ai._endpoint", return_value="https://example.org/v1"), \
                patch("homework_gemini.detect") as gemini, patch("homework_codex.detect") as codex:
            self.invoke("--generate", KEY)
            chosen = effective(self.task, flow.desktop_settings(flow.state))
            self.assertEqual((chosen["engine"], chosen["effort"]), ("api", "low"))
            gemini.assert_not_called()
            codex.assert_not_called()

    def test_model_and_effort_preserve_provider_without_explicit_engine(self):
        flow = self.flow()
        flow.state.update(engine="api", api_model="vendor/chat", api_effort="low")
        with patch("homework_ai._endpoint", return_value="https://example.org/v1"), \
                patch("homework_codex.detect") as codex, patch("homework_gemini.detect") as gemini:
            for target in (("--generate", KEY), ("--prepare",)):
                self.invoke(*target, "--effort", "high")
                self.assertEqual(flow.api_override, ("vendor/chat", "high"))
                self.assertEqual(flow.run.call_args.kwargs["engine"], "api")
                self.invoke(*target, "--model", "vendor/other")
                self.assertEqual(flow.api_override, ("vendor/other", ""))
                self.assertEqual(flow.run.call_args.kwargs["engine"], "api")
            self.assertEqual((flow.state["api_model"], flow.state["api_effort"]), ("vendor/chat", "low"))
            codex.assert_not_called()
            gemini.assert_not_called()

    def test_cli_options_follow_task_override_and_explicit_engine_takes_precedence(self):
        flow = self.flow()
        flow.state.update(engine="off", api_model="vendor/default", smart_routing=True, route_engines=["gemini"])
        original = dict(engine="api", model="vendor/task", effort="medium")
        self.task["ai_override"] = dict(original)
        with patch("homework_ai._endpoint", return_value="https://example.org/v1"), \
                patch("homework_codex.detect") as codex, patch("homework_gemini.detect") as gemini, \
                patch("homework_deepseek.key", return_value="dummy"):
            self.invoke("--generate", KEY, "--effort", "high")
            self.assertEqual(flow.api_override, ("vendor/task", "high"))
            self.assertFalse(flow.use_task_ai)
            self.invoke("--generate", KEY, "--engine", "deepseek", "--model", "deepseek-flash")
            self.assertEqual(flow.engine_override, ("deepseek-flash", ""))
            self.assertEqual(flow.run.call_args.kwargs["engine"], "deepseek")
            self.assertFalse(flow.use_task_ai)
            self.assertEqual(self.task["ai_override"], original)
            self.invoke("--prepare", "--effort", "medium", code=2)
            self.invoke("--prepare", "--engine", "api", "--effort", "high")
            self.assertEqual(flow.api_override, ("vendor/default", "high"))
            codex.assert_not_called()
            gemini.assert_not_called()

    def test_cli_options_never_bypass_routing_allowlist_or_activate_disabled_engine_by_effort(self):
        flow = self.flow()
        flow.state.update(api_model="vendor/chat", codex_model="old")
        with patch("homework_ai._endpoint", return_value="https://example.org/v1"), \
                patch("homework_codex.detect") as codex, patch("homework_gemini.detect") as gemini:
            self.invoke("--generate", KEY, "--effort", "high", code=1)
            flow.state.update(engine="codex", smart_routing=True, route_engines=["api", "gemini"])
            self.invoke("--generate", KEY, "--effort", "high", code=2)
            self.invoke("--prepare", "--model", "vendor/sample", code=2)
            flow.run.assert_not_called()
            flow.state.update(route_engines=["api"])
            self.invoke("--generate", KEY, "--effort", "high")
            self.assertEqual(flow.api_override, ("vendor/chat", "high"))
            self.assertEqual(flow.run.call_args.kwargs["engine"], "api")
            codex.assert_not_called()
            gemini.assert_not_called()

    def test_compatible_api_once_and_no_private_progress(self):
        flow = self.flow()
        with patch("homework_ai._endpoint", return_value="https://example.org/v1"):
            for args in (("--generate", KEY), ("--prepare",)):
                self.invoke(*args, "--engine", "api", "--model", "vendor/chat", "--effort", "high")
                self.assertEqual(flow.api_override, ("vendor/chat", "high"))
                self.assertEqual(flow.run.call_args.kwargs["engine"], "api")
                self.assertFalse(flow.use_task_ai)
                self.assertEqual(flow.state["engine"], "off")
            self.invoke("--todos")
            flow.run.assert_called_with("sync", prepare=False, engine="off")
            self.task["status"] = "error"
            self.assertEqual(self.invoke("--todos", code=1)["error"], "incomplete")
            flow.run.side_effect = ValueError(SECRET)
            self.assertEqual(self.invoke("--todos", code=1)["error"], "operation_failed")

    def test_api_empty_task_model_inherits_account_before_environment(self):
        flow = self.flow()
        flow.state.update(engine="codex", api_model="vendor/default", api_effort="low")
        self.task["ai_override"] = dict(engine="api", model="", effort="high")
        with patch.dict(os.environ, {"CHANGKE_AI_BASE_URL": "https://example.invalid/v1", "CHANGKE_AI_MODEL": ""}):
            self.invoke("--generate", KEY)
            self.assertEqual(flow.api_override, ("vendor/default", "high"))
            flow.run.assert_called_once_with("generate", KEY, "version", "", engine="api")
            self.assertTrue(flow.use_task_ai)
            self.assertEqual(self.task["ai_override"]["model"], "")
            self.assertEqual(flow.state["api_effort"], "low")

    def test_prepare_exit_status_only_tracks_current_batch(self):
        flow = self.flow()
        self.jobs[KEY] = dict(self.job, group="previous")
        self.save()
        args = ("--prepare", "--engine", "api", "--model", "vendor/demo")
        with patch("homework_ai._endpoint", return_value="https://example.invalid/v1"):
            self.assertEqual(self.invoke(*args)["tasks"][0]["job_status"], "paused")
            self.jobs[KEY].update(group=flow.group, status="failed")
            self.save()
            self.assertEqual(self.invoke(*args, code=1)["error"], "incomplete")

    def test_probe_is_not_lms_authenticated_and_no_fallback_when_unconfigured(self):
        with patch("homework_engines.test_engine", return_value=SECRET) as probe, \
                patch("homework_ai._endpoint", return_value="") as endpoint:
            self.invoke("--test-engine", "--engine", "api", "--model", "vendor/chat", code=1)
            probe.assert_not_called()
            endpoint.return_value = "https://example.org/v1"
            result = self.invoke("--test-engine", "--engine", "api", "--model", "vendor/chat")
            self.assertEqual(result, {"ok": True, "action": "test-engine", "engine": "api"})
            self.assertEqual(probe.call_args.args, ("api", "vendor/chat", ""))
        self.login.assert_not_called()

    def test_offline_round_trip_with_visual_api_and_resuming_after_provider_failure(self):
        from homework_lms import Assignment, Attachment
        image = io.BytesIO()
        Image.new("RGB", (11, 9), "green").save(image, "PNG")
        self.directory = self.directory / "sample"
        self.login.side_effect = None
        task = Assignment(12, 34, "课程", "试题", "homework", "", "说明图中颜色",
                          (Attachment(18, "plot.png", 0, "", True),))

        def download(file, parent):
            path = parent / file.key / file.name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(image.getvalue() + b"hidden")
            return path

        answer = dict(complete=True, checks=[], files=[dict(name="结果.docx", content="# 图示\n绿色")], zip="")
        error, ok = requests.Response(), requests.Response()
        error.status_code, ok.status_code = 503, 200
        ok._content = json.dumps({"choices": [{"message": {"content": json.dumps(answer)}}]}).encode()
        env = dict(CHANGKE_AI_VISION="1", CHANGKE_AI_KEY=SECRET, CHANGKE_AI_MODEL="fallback",
                   CHANGKE_AI_BASE_URL="https://example.invalid/v1", CHANGKE_LAB_IMAGE="")
        with patch.dict(os.environ, env), patch("homework_lms.HomeworkLMS") as backend, \
                patch.object(requests.Session, "send", side_effect=[error, ok]) as send:
            lms = backend.return_value
            lms.account.return_value = 9
            lms.todos.return_value = [task]
            lms.detail.side_effect = lambda a: a
            lms.courseware.return_value = []
            lms.download.side_effect = download
            self.invoke("--todos")
            send.assert_not_called()
            self.invoke("--generate", KEY, "--engine", "api", "--model", "vendor/chat", "--effort", "high", code=1)
            progress = self.invoke("--status", KEY)["tasks"][0]
            self.assertTrue(progress["resumable"])
            result = self.invoke("--resume", KEY)["tasks"][0]
            self.assertEqual((result["status"], result["job_status"], result["attempt"]),
                             ("generated", "done", 2))
            self.assertEqual(send.call_count, 2)
            for call in send.call_args_list:
                request = call.args[0]
                self.assertEqual(request.url, "https://example.invalid/v1/chat/completions")
                payload = json.loads(request.body)
                self.assertEqual(payload["model"], "vendor/chat")
                self.assertEqual(payload["reasoning_effort"], "high")
                self.assertNotIn(SECRET, repr(payload))
                parts = payload["messages"][1]["content"]
                self.assertEqual([p["type"] for p in parts], ["text", "image_url"])
                raw = base64.b64decode(parts[1]["image_url"]["url"].split(",")[1])
                self.assertNotIn(b"hidden", raw)
            lms.submissions.assert_not_called()
