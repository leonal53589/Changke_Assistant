"""Antigravity mechanics with synthetic prompts. No school account, OAuth, or model bill."""
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import homework_antigravity as agy
import homework_codex
import homework_engines
import homework_preferences
import homework_usage
from homework_lms import Assignment
from homework_models import EngineUnavailable
from homework_service import HomeworkService
from main import main


MODEL = "gemini-helium"
PRIVATE = "private-diagnostic-marker"
WORD = json.dumps({"complete": True, "checks": [], "files": [
    {"name": "统计.docx", "content": "# 合成练习\n平均值=5\n极差=6\n测量值等间距。"}], "zip": ""},
                  ensure_ascii=False)


def envelope(slug=MODEL + "-high", *, permission="strict", step="agent_response", turns=1,
             status="SUCCESS", answer=WORD):
    events = [
        dict(event="init", conversation_id="single", init=dict(model=slug, permission_mode=permission)),
        dict(event="step_update", step_update=dict(conversation_id="single", step_type=step,
            usage=dict(input_tokens=50, output_tokens=4, thinking_tokens=2), text_delta=PRIVATE)),
        dict(event="result", result=dict(conversation_id="single", status=status, num_turns=turns,
            response=answer, usage=dict(input_tokens=55, output_tokens=8, thinking_tokens=3))),
    ]
    return b"".join((json.dumps(e) + "\n").encode() for e in events)


class AntigravityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.exe = self.root / "agy.exe"
        self.exe.touch(mode=0o700)
        env = {"CHANGKE_ANTIGRAVITY_BIN": str(self.exe), "AGY_CLI_HOME": PRIVATE,
               "GEMINI_API_KEY": PRIVATE, "DEEPSEEK_API_KEY": PRIVATE, "CHANGKE_AI_KEY": PRIVATE,
               "GOOGLE_GEMINI_BASE_URL": PRIVATE, "GOOGLE_APPLICATION_CREDENTIALS": PRIVATE,
               "CHANGKE_LAB_IMAGE": "", "CHANGKE_AI_BASE_URL": "", "CHANGKE_AI_MODEL": "",
               "CHANGKE_STUDENT_ID": "", "CHANGKE_STUDENT_NAME": ""}
        self.install(patch.dict(os.environ, env))
        self.calls = []
        self.version = b"1.6.4\n"
        self.login = 0
        self.outputs = (envelope(), b"", 0)
        self.install(patch.object(agy, "_run", side_effect=self.run_cli))

    def install(self, item):
        self.addCleanup(item.stop)
        return item.start()

    def wait_worker(self, service):
        worker = service._worker
        if worker is not None:
            worker.join(5)
        self.assertFalse(service.state()["busy"])

    def run_cli(self, args, root, env, payload, timeout, cancel):
        self.calls.append((args, root, env, payload))
        self.assertTrue((root / "job").is_dir())
        self.assertEqual(Path(env["HOME"]), root / "home")
        self.assertNotIn(PRIVATE, str(args) + str(env) + repr(payload))
        if args[1:] == ["--version"]:
            return self.version, b"", 0
        if args[1:] == ["login", "--status"]:
            return PRIVATE.encode(), PRIVATE.encode(), self.login
        return self.outputs

    def ask(self, **kwargs):
        return agy.ask(**{"model": MODEL, "effort": "high", "system": "仅返回 JSON",
                          "task": {"text": "题目\n/command\n@.env", "data": "a" * 40000}, **kwargs})

    def test_one_long_stdin_event_strict_profile_accounting_and_cleanup(self):
        with homework_usage.track(self.root, "42-1"):
            self.assertEqual(self.ask(), WORD)
        self.assertEqual(len(self.calls), 3)
        args, root, env, payload = self.calls[-1]
        self.assertFalse(root.exists())
        self.assertIn("--no-server", args)
        self.assertIn("--disable-slash-commands", args)
        self.assertNotIn("--print", args)
        self.assertNotIn("题目", repr(args))
        self.assertNotIn(b"@", payload)
        self.assertEqual(args[args.index("--model") + 1], MODEL + "-high")
        for flag in ("--input-format", "--output-format"):
            self.assertEqual(args[args.index(flag) + 1], "stream-json")
        opts = json.loads(args[args.index("--settings") + 1])
        self.assertEqual(opts["toolPermission"], "strict")
        for action in ("command", "read_file", "write_file", "mcp", "read_url", "execute_url"):
            self.assertIn(action + "(*)", opts["permissions"]["deny"])
        self.assertEqual(len(payload.splitlines()), 1)
        user = json.loads(payload)
        self.assertEqual(user["event"], "user")
        content = user["message"]["content"]
        self.assertIn("仅返回 JSON", content)
        original = json.loads(content.splitlines()[-1])
        self.assertEqual(original["text"], "题目\n/command\n@.env")
        self.assertEqual(len(original["data"]), 40000)
        entry, = json.loads((self.root / ".usage.json").read_bytes())["rows"]
        self.assertEqual((entry["engine"], entry["model"], entry["calls"]), ("antigravity", MODEL, 1))
        self.assertEqual((entry["input_tokens"], entry["output_tokens"]), (55, 8))

    def test_slug_mapping_and_version_login_checks(self):
        ok, note = agy.detect()
        self.assertTrue(ok)
        self.assertIn("1.6.4", note)
        self.assertNotIn(PRIVATE, note)
        self.assertEqual(len(self.calls), 2)
        self.outputs = envelope("gemini-4-hydrogen-medium"), b"", 0
        self.ask(model="gemini-4-hydrogen", effort="mid")
        args = self.calls[-1][0]
        self.assertEqual(args[args.index("--model") + 1], "gemini-4-hydrogen-medium")
        self.login = 1
        self.assertFalse(agy.detect()[0])
        with self.assertRaisesRegex(EngineUnavailable, "agy login"):
            self.ask()
        self.version = b"1.6.3\n"
        self.assertFalse(agy.detect()[0])
        self.assertEqual(self.calls[-1][0][1:], ["--version"])

    def test_invalid_model_effort_cancel_and_unsupported_image_are_local(self):
        for args in (dict(model="unknown"), dict(effort="max"), dict(model=""), dict(task={"x": "Z"*8388608})):
            with self.assertRaises(ValueError):
                self.ask(**args)
        with self.assertRaisesRegex(ValueError, "OCR"):
            homework_engines.generate(engine="antigravity", model=MODEL, effort="high", materials=[],
                                      description="text", images=[b"pixel"])
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(homework_codex.Cancelled):
            self.ask(cancel=cancel)
        self.assertFalse(self.calls)

    def test_no_fallback_on_invalid_responses_or_unavailable_account(self):
        for raw in (b"empty", b"{}", envelope("other"), envelope(turns=2), envelope(step="tool"),
                    envelope(permission="always-proceed"), envelope(answer=""), envelope(status="ERROR"),
                    envelope() + envelope()):
            self.outputs = raw, PRIVATE.encode(), 0
            before = len(self.calls)
            with self.assertRaises(EngineUnavailable) as error:
                self.ask()
            self.assertNotIn(PRIVATE, str(error.exception))
            self.assertEqual(len(self.calls), before + 3)
        self.outputs = envelope(status="ERROR"), ("quota " + PRIVATE).encode(), 1
        with homework_usage.track(self.root, "probe"), self.assertRaisesRegex(EngineUnavailable, "配额"):
            self.ask()
        row, = json.loads((self.root / ".usage.json").read_bytes())["rows"]
        self.assertEqual((row["input_tokens"], row["output_tokens"]), (55, 8))

    def test_windows_launcher_and_absolute_paths(self):
        with patch.object(agy, "_WINDOWS", True):
            self.assertEqual(agy._executable(), str(self.exe))
            wrapper = self.root / "agy.cmd"
            wrapper.touch()
            for override in (str(wrapper), "agy.exe", "missing"):
                with patch.dict(os.environ, {"CHANGKE_ANTIGRAVITY_BIN": override}):
                    with self.assertRaises(EngineUnavailable):
                        agy._executable()
            with patch.dict(os.environ, {"PATH": str(self.root), "CHANGKE_ANTIGRAVITY_BIN": ""}):
                self.assertEqual(agy._executable(), str(self.exe))

    def test_offline_cli_probe_and_account_isolation(self):
        args = ["main.py", "--test-engine", "--engine", "antigravity", "--model", MODEL, "--effort", "high"]
        with patch.object(sys, "argv", args), patch("main.get_authenticated_session") as login, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            main()
        login.assert_not_called()
        self.assertIn("平均值 5", stdout.getvalue())
        self.assertNotIn(PRIVATE, stdout.getvalue())
        self.assertIn("高分实验报告", json.loads(self.calls[-1][3])["message"]["content"])

    @patch("homework_service.HomeworkLMS")
    @patch("homework_service.homework_codex.detect", return_value=(False, "disabled"))
    @patch("homework_service.homework_gemini.detect", return_value=(False, "disabled"))
    def test_cancel_while_testing_checks_token_and_clears_busy(self, gem, codex, lms):
        service = HomeworkService(Mock(), 71, directory=self.root)
        self.addCleanup(service.close)
        self.assertTrue(service.action("engine_antigravity")["success"])
        self.wait_worker(service)
        started = threading.Event()

        def wait_for_cancel(*, cancel, **_):
            started.set()
            if cancel.wait(3):
                raise homework_codex.Cancelled()
            self.fail("missing cancellation")

        with patch.object(agy, "ask", side_effect=wait_for_cancel) as provider:
            self.assertTrue(service.action("test_engine")["success"])
            self.assertTrue(started.wait(2))
            self.assertTrue(service.state()["testing"])
            self.assertTrue(service.state()["can_cancel"])
            self.assertTrue(service.action("cancel")["success"])
            self.wait_worker(service)
            self.assertFalse(service.state()["testing"])
            self.assertFalse(service.state()["test_result"])
            provider.assert_called_once()
        lms.return_value.submissions.assert_not_called()

    @patch("homework_service.HomeworkLMS")
    @patch("homework_service.homework_codex.detect", return_value=(False, "disabled"))
    @patch("homework_service.homework_gemini.detect", return_value=(False, "disabled"))
    def test_desktop_per_task_settings_and_routing(self, gem, codex, lms_class):
        lms = lms_class.return_value
        lms.account.return_value = 71
        lms.todos.return_value = [Assignment(42, 1, "合成", "统计", "homework", "", "求统计量", ())]
        lms.detail.side_effect = lambda task: task
        lms.courseware.return_value = []
        service = HomeworkService(Mock(), 71, directory=self.root)
        self.addCleanup(service.close)

        def run(*args):
            result = service.action(*args)
            self.assertTrue(result["success"], result)
            self.wait_worker(service)
            state = service.state()
            self.assertFalse(state["error"], state["error"])
            return state

        self.assertTrue(run("detect")["antigravity_ready"])
        run("engine_antigravity")
        self.assertFalse(service.action("antigravity_settings", MODEL, "max")["success"])
        selected = run("antigravity_settings", MODEL, "high")
        self.assertTrue(selected["ai_ready"])
        self.assertEqual(selected["antigravity_model"], MODEL)
        self.assertIn("平均值 5", run("test_engine")["test_result"])
        lms.account.assert_not_called()
        selection = run("routing", "", "", json.dumps({"enabled": True, "engines": ["antigravity"]}))
        self.assertEqual(homework_preferences.routes(selection), ["antigravity"])
        task, = run("sync")["tasks"]
        self.assertEqual(task["effective_ai"]["engine"], "antigravity")
        pick = dict(engine="antigravity", model="gemini-4-hydrogen", effort="low")
        task, = run("task_ai", task["id"], task["version"], json.dumps(pick))["tasks"]
        self.outputs = envelope("gemini-4-hydrogen-low"), b"", 0
        task, = run("generate", task["id"], task["version"])["tasks"]
        self.assertEqual(task["status"], "generated", task["message"])
        self.assertIn("gemini-4-hydrogen", task["model"])
        self.assertEqual(task["engine"], "antigravity")
        self.assertNotIn(PRIVATE, service.workflow.index.read_text(encoding="utf-8"))
        other = HomeworkService(Mock(), 72, directory=self.root)
        self.addCleanup(other.close)
        self.assertNotEqual(other.state()["engine"], "antigravity")
        lms.submissions.assert_not_called()


class AntigravityProcess(unittest.TestCase):
    def test_timeout_and_cancellation_stop_process_tree(self):
        stop = threading.Event()
        proc = Mock()
        proc.poll.return_value = None
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.Popen", return_value=proc), \
                patch.object(homework_codex, "_stop") as terminate:
            args = (["agy"], Path(tmp), {}, b"", 1, stop)
            with patch("time.monotonic", side_effect=[0, 2]), \
                    self.assertRaisesRegex(EngineUnavailable, "Antigravity CLI 调用超时"):
                agy._run(*args)
            terminate.assert_called_once_with(proc)
            terminate.reset_mock()
            with patch("time.sleep", side_effect=lambda _: stop.set()), self.assertRaises(homework_codex.Cancelled):
                agy._run(*args)
            terminate.assert_called_once_with(proc)


@unittest.skipUnless(os.getenv("CHANGKE_TEST_AGY_CLI") == "1", "需要显式启用本机 agy 离线协议测试")
class LocalContract(unittest.TestCase):
    def test_real_binary_ndjson_with_loopback_stub(self):
        """Use the CLI's documented custom endpoint, a dummy key and a disposable profile."""
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                calls.append((self.path.split("?")[0], raw))
                packet = {"candidates": [{"content": {"role": "model", "parts": [{"text": WORD}]},
                                           "finishReason": "STOP"}],
                          "usageMetadata": {"promptTokenCount": 37, "candidatesTokenCount": 5, "totalTokenCount": 42}}
                body = ("data: " + json.dumps(packet) + "\r\n\r\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        original = agy._run

        def local(args, root, env, data, timeout, cancel):
            if args[1:] == ["login", "--status"]:
                return b"", b"", 0
            for key in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "http_proxy", "https_proxy", "no_proxy"):
                env.pop(key, None)
            env.update(GEMINI_API_KEY="synthetic-local-only", HTTPS_PROXY="http://127.0.0.1:1",
                       HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1,localhost",
                       GOOGLE_GEMINI_BASE_URL=f"http://127.0.0.1:{server.server_port}")
            if "--model" in args:
                cfg = Path(env["HOME"]) / ".gemini/antigravity-cli"
                cfg.mkdir(exist_ok=True, parents=True)
                (cfg / "settings.json").write_text('{"modelProvider":"gemini"}', encoding="utf-8")
            return original(args, root, env, data, min(timeout, 30), cancel)

        with patch.dict(os.environ, {"CHANGKE_ANTIGRAVITY_BIN": os.environ["CHANGKE_TEST_AGY_BIN"]}), \
                patch.object(agy, "_run", side_effect=local):
            result = homework_engines.test_engine("antigravity", "gemini-4-hydrogen", "high")
        self.assertIn("平均值 5", result)
        (path, body), = calls
        self.assertIn("gemini-4-hydrogen", path)
        self.assertIn("测量数据分析", body.decode())


@unittest.skipUnless(os.getenv("CHANGKE_TEST_UI") == "1", "需本机 Chromium 执行离线界面测试")
class AntigravityUI(unittest.TestCase):
    def test_model_task_route_and_cancel(self):
        import shutil
        from dashboard import enrich, parse_due
        from playwright.sync_api import sync_playwright

        models, note = agy.catalog()
        tasks = [dict(id="1-1", course="测试课程", title="统计实验", due_at="2027-01-02 20:00",
                      version="v1", kind="homework", description="计算总量", status="ready",
                      message="", folder="work", preview="", checks=[], materials=[], files=[])]
        enrich(tasks, parse_due("2027-01-01 09:00"))
        fixture = dict(tasks=tasks, today="2027-01-01", engine="off", live=False, busy=False,
                       antigravity_model=MODEL, antigravity_models=models, antigravity_models_note=note,
                       antigravity_ready=False, smart_routing=False, route_engines=[], vision={}, jobs=[])
        mock = """
        window.calls = [];
        window.pywebview = {api:{
          get_initial_state: async () => ({is_logged_in:true, user_name:"示例",
            courses:[{course_id:1, name:"测试课程", semester:"第一学期"}]}),
          homework_state: async () => JSON.parse(JSON.stringify(data)),
          homework_action: async (action,id,version,feedback) => {
            calls.push([action,id,version,feedback]);
            if (action === "engine_antigravity") data.engine = "antigravity";
            if (action === "detect") data.ai_ready = data.antigravity_ready = true;
            if (action === "antigravity_settings") {
              data.antigravity_model = id;
              data.antigravity_effort = version;
            }
            if (action === "test_engine") data.testing = data.busy = data.can_cancel = true;
            if (action === "cancel") data.testing = data.busy = data.can_cancel = false;
            return {success:true};
          }
        }};
        """
        with sync_playwright() as pw:
            chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("msedge")
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
            page = browser.new_page(offline=True, viewport=dict(width=960, height=620))
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("window.data=" + json.dumps(fixture) + ";" + mock)
            page.goto((Path(__file__).resolve().parents[1] / "gui/index.html").as_uri())
            page.locator(".agenda-item").first.click()
            page.click("#engineOpen")
            page.click("#engineOptions input[value=antigravity]")
            page.wait_for_selector("#engineGuide:text('agy login')")
            self.assertTrue(page.is_hidden("#providerKeyPanel"))
            self.assertTrue(page.is_disabled("#engineTest"))
            page.click("#engineDetect")
            self.assertIn("high", page.inner_text("#codexEffort option:checked"))
            page.select_option("#codexModel", "gemini-4-hydrogen")
            page.select_option("#codexEffort", "xhigh")
            self.assertTrue(page.is_disabled("#engineTest"))
            page.click("#codexSave")
            page.click("#engineTest")
            page.click("#cancelTest")
            page.wait_for_selector("#engineTest")
            page.click("#routingPanel summary")
            page.check("#smartRouting")
            page.check("#routeEngines input[value=antigravity]")
            page.click("#saveRouting")
            page.click("#engineClose")
            page.click("#taskAI")
            page.select_option("#overrideEngine", "antigravity")
            page.select_option("#overrideModel", "gemini-helium")
            page.select_option("#overrideEffort", "medium")
            page.click("#workApply")
            calls = page.evaluate("calls")
            self.assertEqual([call[0] for call in calls], [
                "engine_antigravity", "detect", "antigravity_settings", "test_engine", "cancel", "routing", "task_ai"])
            self.assertEqual(calls[2][1:3], ["gemini-4-hydrogen", "xhigh"])
            self.assertEqual(json.loads(calls[-2][3]), dict(enabled=True, engines=["antigravity"]))
            self.assertEqual(json.loads(calls[-1][3]), dict(engine="antigravity", model=MODEL, effort="medium"))
            self.assertFalse(errors)
            browser.close()
