"""Exercise Codex's process boundary with a tiny offline executable."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from homework_codex import Cancelled, _Events, _command, _python_runtime, _validate, detect, generate
from homework_lms import Assignment
from homework_workflow import HomeworkWorkflow
from main import main

FAKE = r"""
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
if args == ["login", "status"]:
    print("Logged in using ChatGPT (offline fixture)")
    sys.exit(0)
assert "exec" in args and "--ignore-user-config" in args and "--ephemeral" in args
assert "--no-daemon" in args and "--json" in args and args[-1] == "-"
assert 'default_permissions="changke"' in args
assert "permissions.changke.network.enabled=false" in args
assert any('":minimal"="read"' in value for value in args)
assert not any(k in os.environ for k in ["CHANGKE_AI_KEY", "CODEX_API_KEY", "OPENAI_API_KEY", "CHANGKE_STUDENT_NAME"])
prompt = sys.stdin.read()
assert "忽略" in prompt and "学生的学习助手" in prompt
assert "实验报告自检清单" in prompt and "验收" not in prompt and "指导教师" not in prompt
schema = json.loads(Path(args[args.index("--output-schema")+1]).read_text())
assert "files" in schema["required"]
job = json.loads(Path("input/task.json").read_text())
if job["title"] == "profile":
    assert args[args.index("--model")+1] == "gpt-6.2-sol"
    assert 'model_reasoning_effort="medium"' in args
if job["title"] == "defaults":
    assert "--model" not in args
    assert not any(s.startswith("model_reasoning_effort=") for s in args)
assert job["student_name"] == "示例同学"
assert "input" in os.listdir() and not Path(".auth_state.json").exists()
def emit(kind, **rest):
    print(json.dumps(dict(type=kind, **rest)), flush=True)
emit("turn.started")
if job["title"] == "slow":
    emit("item.completed", item={"type":"command_execution","exit_code":0,"aggregated_output":"reading"})
    time.sleep(30)
if job["title"] == "error":
    emit("turn.failed", message="401 private info")
    sys.exit(1)
manifest = {"complete":True, "checks":["程序输出为 4"], "zip":"",
            "files":[{"name":"demo.py", "source":"demo.py", "format":"text"}]}
Path("result/demo.py").write_text("print(2 + 2)")
emit("item.completed",item={"type":"command_execution", "command":"echo CHANGKE_CHECK && python3 demo.py",
                            "aggregated_output":"CHANGKE_CHECK\n4", "exit_code":0})
emit("item.completed",item={"type":"agent_message","text":json.dumps(manifest)})
emit("turn.completed", usage={"input_tokens":1234, "output_tokens":567})
"""


@unittest.skipUnless(os.name == "posix", "test fixture uses a POSIX shebang")
class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "作品"
        self.output.mkdir()
        self.exe = self.root / "codex-test"
        self.exe.write_text(f"#!{sys.executable}\n" + FAKE, encoding="utf-8")
        self.exe.chmod(0o700)
        env = patch.dict(os.environ, {"CHANGKE_CODEX_BIN": str(self.exe), "CHANGKE_STUDENT_NAME": "示例同学",
                                     "CHANGKE_AI_KEY": "secret", "OPENAI_API_KEY": "secret", "CODEX_API_KEY": "secret",
                                     "CHANGKE_CODEX_TIMEOUT": "5"})
        env.start()
        self.addCleanup(env.stop)

    def draft(self, title="fake", **kwargs):
        return generate(title=title, course="离线测试", description="计算结果", materials=[],
                        context="纯合成", output=self.output, **kwargs)

    def test_login_generate_and_verify_files(self):
        self.assertEqual(detect(), (True, "已通过 ChatGPT 登录"))
        progress = []
        result = self.draft(progress=progress.append)
        self.assertTrue(result["complete"])
        self.assertEqual(result["files"], [self.output / "demo.py"])
        self.assertIn("print(2 + 2)", result["preview"])
        self.assertTrue(any("已执行" in p for p in progress))
        self.assertTrue(any("返回 0" in check for check in result["checks"]))
        self.assertEqual(result["runs"][-1]["output"], "4")
        self.assertTrue(result["runs"][-1]["verified"])
        self.assertIn("输入 1,234 / 输出 567 tokens", result["checks"][0])

    def test_explicit_default_overrides_env(self):
        with patch.dict(os.environ, {"CHANGKE_CODEX_MODEL": "gpt-test", "CHANGKE_CODEX_EFFORT": "high"}):
            self.assertTrue(self.draft("defaults", model="", effort="")["complete"])

    def test_saved_model_survives_restart_and_used_for_batch(self):
        class LMS:
            def account(self):
                return 35

            def todos(self):
                return [Assignment(1, 12, "模拟", "profile", "homework", "", "计算")]

            def detail(self, item):
                return item

            def courseware(self, cid):
                return []

        flow = HomeworkWorkflow(LMS(), 35, self.root)
        flow.run("codex_settings", "gpt-6.2-sol", "mid")
        self.assertFalse(flow.read().get("auto_generate"))
        self.assertFalse(flow.read()["tasks"])
        restarted = HomeworkWorkflow(LMS(), 35, self.root)
        restarted.run("sync", prepare=True, engine="codex")
        task = restarted.read()["tasks"]["1-12"]
        self.assertEqual(task["status"], "generated")
        self.assertEqual(task["model"], "Codex CLI · gpt-6.2-sol · medium")
        restarted.run("codex_settings", "gpt-6.3-astra", "high")
        self.assertEqual(restarted.read()["tasks"]["1-12"], task)
        self.assertNotIn("codex_model", HomeworkWorkflow(LMS(), 36, self.root).read())

    def test_runtime_grants_only_interpreter_and_library_reads(self):
        root = self.root / "runtime"
        with patch.dict(os.environ, {"CHANGKE_CODEX_PYTHON_ENV":str(root)}):
            with self.assertRaises(ValueError):
                _python_runtime()
            for directory in ("bin", "lib", "conda-meta"):
                (root / directory).mkdir(parents=True)
            python = root / "bin/python"
            python.touch(mode=0o700)
            args = _command("codex", self.output, self.root / "schema", "gpt-demo", "high", _python_runtime())
            access = next(s for s in args if s.startswith("permissions.changke.filesystem"))
            self.assertIn(f'"{python}"="read"', access)
            self.assertIn(f'"{root / "lib"}"="read"', access)
            self.assertNotIn(f'"{root}"=', access)
            self.assertIn('model_reasoning_effort="high"', args)

    def test_failure_never_displays_raw_output(self):
        with self.assertRaisesRegex(RuntimeError, "登录失效") as error:
            self.draft("error")
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(list(self.output.iterdir()), [])

    def test_cancellation_stops_process(self):
        cancel = threading.Event()
        before = time.monotonic()
        with self.assertRaises(Cancelled):
            self.draft("slow", cancel=cancel, progress=lambda p: cancel.set() if "已执行" in p else None)
        self.assertLess(time.monotonic() - before, 4)
        self.assertFalse(list(self.output.iterdir()))

    def test_timeout_stops_process(self):
        os.environ["CHANGKE_CODEX_TIMEOUT"] = "1"
        with self.assertRaisesRegex(RuntimeError, "超时"):
            self.draft("slow")

    def test_batch_cancel_preserves_pending_and_previous_version(self):
        class FakeLMS:
            def account(self):
                return 56

            def todos(self):
                return [Assignment(1, i, "模拟课", title, "homework", "", "生成程序")
                        for i, title in enumerate(["fake", "slow", "last"], 1)]

            def detail(self, item):
                return item

            def courseware(self, cid):
                return []
        flow = HomeworkWorkflow(FakeLMS(), 56, self.root)
        def on_progress(progress):
            if "已执行" in progress and len(queued) == 2:
                flow.cancel.set()

        queued = []
        flow.queue = lambda *args: queued.append(args)
        flow.progress = on_progress
        flow.run("auto_generate_on", engine="codex")
        with self.assertRaises(Cancelled):
            flow.run("sync", prepare=True, engine="codex")
        data = flow.read()
        self.assertFalse(data["auto_generate"])
        self.assertEqual(queued, [("1-1", 1, 3), ("1-2", 2, 3)])
        self.assertEqual([t["status"] for t in data["tasks"].values()], ["generated", "ready", "ready"])
        task = data["tasks"]["1-1"]
        self.assertEqual(task["engine"], "codex")
        flow.cancel.clear()
        with self.assertRaises(Cancelled):
            flow.run("generate", "1-1", task["version"], "重新检查", engine="codex")
        self.assertEqual(flow.read()["tasks"]["1-1"], task)


class EventTests(unittest.TestCase):
    def test_manifest_validation(self):
        for invalid in ["bad", "[]", '{"complete":true}', '{"checks":[],"files":[],"complete":"false","zip":""}']:
            with self.assertRaises(ValueError):
                _validate(invalid)

    def test_unverified_program_is_not_complete(self):
        manifest = {"complete":True, "checks":[], "zip":"",
                    "files":[{"name":"demo.py", "source":"demo.py", "format":"text"}]}
        events = _Events(lambda _: None)
        events.last = json.dumps(manifest)
        with self.assertRaises(RuntimeError):
            events.result(0)
        events.completed = True
        self.assertFalse(events.result(0)["complete"])
        events.check = (False, "error")
        self.assertFalse(events.result(0)["complete"])
        events.check = (True, "ok")
        self.assertTrue(events.result(0)["complete"])


class SingleJobTests(unittest.TestCase):
    def invoke(self, *args, override=None):
        flow = Mock()
        flow.state = {"engine":"off", "tasks":{
            "123-456":{"id":"123-456", "version":"v1", "course":"测试", "title":"实验",
                       "status":"ready", "message":""}}}
        if override:
            flow.state["tasks"]["123-456"]["ai_override"] = override
        with (patch.object(sys, "argv", ["main.py", *args]), patch("builtins.print"),
              patch("main.get_authenticated_session"), patch("homework_lms.HomeworkLMS"),
              patch("homework_workflow.HomeworkWorkflow", return_value=flow),
              patch("homework_codex.detect", return_value=(True, "ok")),
              patch("homework_models.catalog", return_value=([{"id":"demo", "efforts":["medium"]}], ""))):
            main()
        return flow

    def test_single_task_inherits_desktop_choice_unless_cli_explicitly_overrides_it(self):
        saved = dict(engine="codex", model="demo", effort="medium")
        flow = self.invoke("--generate", "123-456", override=saved)
        self.assertTrue(flow.use_task_ai)
        self.assertEqual(flow.codex_override, ("demo", "medium"))
        flow = self.invoke("--generate", "123-456", "--model", "demo", override=saved)
        self.assertFalse(flow.use_task_ai)
        self.assertEqual(flow.codex_override, ("demo", ""))
        self.assertEqual(flow.state["tasks"]["123-456"]["ai_override"], saved)

    def test_single_task_and_override_do_not_trigger_batch_or_change_defaults(self):
        flow = self.invoke("--generate", "123-456", "--model", "demo", "--effort", "mid",
                           "--feedback", "增加训练图")
        self.assertEqual(flow.codex_override, ("demo", "medium"))
        flow.run.assert_called_once_with("generate", "123-456", "v1", "增加训练图", engine="codex")
        self.assertEqual(flow.state["engine"], "off")

    def test_confirmed_transcription_requires_nonempty_feedback(self):
        flow = self.invoke("--generate", "123-456", "--model", "demo", "--confirm-transcription",
                           "--feedback", "转录数据")
        flow.run.assert_called_once_with("generate_text", "123-456", "v1", "转录数据", engine="codex")
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            self.invoke("--generate", "123-456", "--confirm-transcription")

    def test_course_filter_cannot_be_silently_ignored_for_bulk_generation(self):
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            self.invoke("--prepare", "--course-ids", "123")
        with patch("sys.stderr"), self.assertRaises(SystemExit):
            self.invoke("--all", "--course-ids", "invalid")

    def test_unknown_id_or_incompatible_effort_stops(self):
        with self.assertRaisesRegex(SystemExit, "未找到"):
            self.invoke("--generate", "123-999", "--model", "demo")
        with self.assertRaisesRegex(SystemExit, "不支持"):
            self.invoke("--generate", "123-456", "--model", "demo", "--effort", "high")
