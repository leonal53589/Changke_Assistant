"""Run a single batch of targeted edits through each offline transport."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import requests

import homework_codex
import homework_engines as engines
import homework_usage


PROMPT = "按序号修改选区，返回 JSON。"
TASK = {"annotations": [{"id": 1, "text": "原文 @.env", "instruction": "精简"},
                        {"id": 2, "text": "结论", "instruction": "改成摘要"}]}
REPLY = json.dumps({"edits": [{"id": 1, "replacement": "正文"}, {"id": 2, "replacement": "摘要"}]})
KEY = "example-test-only"


class AnnotationEngines(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, {"CHANGKE_AI_BASE_URL": "https://example.org/v1", "CHANGKE_AI_KEY": KEY,
                                     "CHANGKE_CODEX_PYTHON_ENV": "should-not-be-read",
                                     "CHANGKE_CODEX_TIMEOUT": "5", "CHANGKE_STUDENT_NAME": "should-not-be-read"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("homework_ai.generate", "homework_codex.generate", "homework_ai.for_stage",
                     "homework_codex.for_stage"):
            block = patch(name, side_effect=AssertionError("Unexpected report generation"))
            block.start()
            self.addCleanup(block.stop)

    def ask(self, engine, model, effort="high", **options):
        with homework_usage.track(self.root, "10-11"):
            return engines.annotate(engine=engine, model=model, effort=effort, task=TASK,
                                    system=PROMPT, api_key=KEY, **options)

    def check_usage(self, engine, model):
        result = homework_usage.summary(self.root, "10-11")
        row, = [r for r in result["models"] if r["engine"] == engine]
        self.assertEqual(row["model"], model)
        self.assertEqual((row["calls"], row["input_tokens"], row["output_tokens"]), (1, 32, 11))
        self.assertNotIn(KEY, (self.root / ".usage.json").read_text(encoding="utf-8"))

    @patch("requests.Session.send")
    def test_apis_send_only_instructions_and_text_once(self, send):
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": REPLY}}],
                                        "usage": {"prompt_tokens": 32, "completion_tokens": 11}}).encode()
        send.return_value = response
        for engine, model in (("api", "vendor/model:v1"), ("deepseek", "deepseek-flash")):
            with self.subTest(engine=engine):
                send.reset_mock()
                self.assertEqual(self.ask(engine, model), REPLY)
                send.assert_called_once()
                request = send.call_args.args[0]
                body = json.loads(request.body)
                sys_msg, user_msg = body["messages"]
                self.assertEqual(sys_msg, {"role": "system", "content": PROMPT})
                self.assertEqual(json.loads(user_msg["content"]), TASK)
                self.assertNotIn(KEY, str(body))
                self.assertNotIn("tools", body)
                self.assertEqual((body["model"], body["reasoning_effort"]), (model, "high"))
                self.check_usage(engine, model)

    @patch("homework_gemini._launcher", return_value=["gemini"])
    @patch("homework_gemini._run")
    def test_gemini_single_turn_no_files_or_skill(self, run, launcher):
        model = "gemini-3.8-flash"
        stats = {"models": {model: {"api": {"totalRequests": 1}, "tokens": {"prompt": 32, "candidates": 11}}},
                 "tools": {"totalCalls": 0}}

        def reply(args, root, env, payload, timeout, cancel):
            if "--version" in args:
                return b"0.64.0", b"", 0
            self.assertEqual(json.loads(payload), TASK)
            self.assertNotIn(b"@", payload)
            self.assertEqual(list((root / "job").iterdir()), [])
            system = Path(env["GEMINI_SYSTEM_MD"]).read_text(encoding="utf-8")
            self.assertIn(PROMPT, system)
            self.assertNotIn("实验报告自检清单", system)
            self.assertEqual(args[args.index("--model") + 1], model)
            self.assertEqual(env["GEMINI_API_KEY"], KEY)
            return json.dumps(dict(response=REPLY, stats=stats)).encode(), b"", 0

        run.side_effect = reply
        self.assertEqual(self.ask("gemini", model, "mid"), REPLY)
        self.assertEqual(run.call_count, 2)  # version and one inference
        self.check_usage("gemini", model)

    @patch("homework_antigravity._executable", return_value="agy")
    @patch("homework_antigravity._run")
    def test_antigravity_single_turn(self, run, executable):
        events = [
            dict(event="init", conversation_id="one", init=dict(model="gemini-helium-high", permission_mode="strict")),
            dict(event="result", result=dict(conversation_id="one", status="SUCCESS", num_turns=1, response=REPLY,
                                             usage=dict(input_tokens=32, output_tokens=11))),
        ]
        reply = "\n".join(map(json.dumps, events)).encode()
        run.side_effect = [(b"1.6.4", b"", 0), (b"", b"", 0), (reply, b"", 0)]
        self.assertEqual(self.ask("antigravity", "gemini-helium"), REPLY)
        self.assertEqual(run.call_count, 3)  # version, login status and one inference
        args, _, _, data, *_ = run.call_args.args
        self.assertEqual(args[args.index("--model") + 1], "gemini-helium-high")
        content = json.loads(data)["message"]["content"]
        self.assertEqual(json.loads(content.splitlines()[-1]), TASK)
        self.assertIn(PROMPT, content)
        self.assertNotIn("实验报告自检清单", content)
        self.check_usage("antigravity", "gemini-helium")

    def test_codex_stdin_and_read_only_schema_on_all_platforms(self):
        script = self.root / "offline.py"
        script.write_text(r"""
import json, os, sys
from pathlib import Path
args = sys.argv
assert '--ephemeral' in args and '--ignore-user-config' in args
assert args[args.index('--model')+1] == 'test-model' and 'model_reasoning_effort="high"' in args
assert 'permissions.changke.network.enabled=false' in args
access = next(a for a in args if a.startswith('permissions.changke.filesystem'))
assert '"write"' not in access and '":minimal"="read"' in access
assert any('shell_tool=false' in a and 'unified_exec=false' in a for a in args)
assert 'skills.config=[{name="high-score-lab-report",enabled=false}]' in args
assert 'project_doc_max_bytes=0' in args
assert any('Do not load or use skills' in a for a in args)
assert not list(Path.cwd().iterdir())
assert 'CHANGKE_AI_KEY' not in os.environ
schema = json.loads(Path(args[args.index('--output-schema')+1]).read_bytes())
assert schema['required'] == ['edits']
assert schema['properties']['edits']['items']['required'] == ['id','replacement']
prompt = sys.stdin.buffer.read().decode('utf-8')
assert '实验报告自检清单' not in prompt and 'should-not-be-read' not in prompt
assert '按序号修改选区' in prompt
assert len(json.loads(prompt.splitlines()[-1])['annotations']) == 2
print(json.dumps(dict(type='item.completed', item=dict(type='error', message='fixture warning'))))
print(json.dumps(dict(type='item.completed', item=dict(type='agent_message', text=%r))))
print(json.dumps(dict(type='turn.completed', usage=dict(input_tokens=32, output_tokens=11))))
""" % REPLY, encoding="utf-8")
        with patch("homework_codex._executable", return_value=sys.executable), \
                patch("homework_codex._launcher", return_value=[sys.executable, "-I", str(script)]):
            self.assertEqual(self.ask("codex", "test-model"), REPLY)
        self.check_usage("codex", "test-model")

    def test_codex_rejects_any_tool_attempt_without_revealing_output(self):
        for kind in ("command_execution", "file_change", "mcp_tool_call", "web_search"):
            events = homework_codex._Events(lambda _: None, text_only=True)
            events.consume(json.dumps({"type": "item.started", "item": {"type": kind, "text": KEY}}).encode())
            events.consume(b'{"type":"turn.completed"}')
            with self.assertRaisesRegex(RuntimeError, "工具") as ctx:
                events.result(0)
            self.assertNotIn(KEY, str(ctx.exception))

    @patch("requests.Session.send")
    def test_reject_before_dispatch_and_cancel_after_call(self, send):
        cancel = threading.Event()
        with self.assertRaises(ValueError):
            self.ask("deepseek", "deepseek-flash", "medium")
        with self.assertRaises(ValueError):
            self.ask("off", "test")
        cancel.set()
        with self.assertRaises(homework_codex.Cancelled):
            self.ask("deepseek", "deepseek-flash", cancel=cancel)
        send.assert_not_called()
        cancel.clear()
        with patch("homework_deepseek.ask", side_effect=lambda **kw: cancel.set() or REPLY) as ask, \
                self.assertRaises(homework_codex.Cancelled):
            self.ask("deepseek", "deepseek-flash", cancel=cancel)
        ask.assert_called_once()


class LocalAnnotationContracts(unittest.TestCase):
    """Opt in to real CLI executables with intercepted requests and disposable profiles."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.calls = []

    def endpoint(self, body):
        calls = self.calls

        class Stub(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                calls.append(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    @unittest.skipUnless(os.getenv("CHANGKE_TEST_CODEX_CLI") == "1", "需显式启用本机 Codex 离线协议测试")
    def test_codex_real_schema_no_shell_or_report_skill(self):
        item = dict(type="message", id="msg_1", role="assistant", content=[dict(type="output_text", text=REPLY)])
        events = [
            dict(type="response.created", response=dict(id="resp_1")),
            dict(type="response.output_item.done", output_index=0, item=item),
            dict(type="response.completed", response=dict(id="resp_1", status="completed", output=[item],
                 usage=dict(input_tokens=32, output_tokens=11, total_tokens=43))),
        ]
        url = self.endpoint(b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events))
        cli = os.environ["CHANGKE_TEST_CODEX_BIN"]
        command = homework_codex._command
        skill = self.root / "skills/high-score-lab-report"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: high-score-lab-report\ndescription: blocked-marker\n---\n"
                                        "Never send this skill.", encoding="utf-8")

        def local(*args, **kwargs):
            cmd = command(*args, **kwargs)
            return [*cmd[:-1], "-c", 'model_provider="stub"', "-c",
                    'model_providers.stub={name="Local",base_url="' + url + '/v1",wire_api="responses",'
                    'request_max_retries=0,stream_max_retries=0,requires_openai_auth=false}', "-"]

        env = dict(HOME=str(self.root), USERPROFILE=str(self.root), CODEX_HOME=str(self.root),
                   PATH=os.environ["PATH"], HTTP_PROXY="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
                   ALL_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1")
        with patch.object(homework_codex, "_env", return_value=env), \
                patch.object(homework_codex, "_command", side_effect=local), \
                patch.dict(os.environ, CHANGKE_CODEX_BIN=cli, CHANGKE_CODEX_TIMEOUT="20"):
            raw = engines.annotate(engine="codex", model="gpt-6.2-sol", effort="high", system=PROMPT, task=TASK)
        self.assertEqual(raw, REPLY)
        request, = self.calls
        body = json.loads(request)
        self.assertFalse(body.get("tools"))
        self.assertEqual(body["text"]["format"]["schema"]["required"], ["edits"])
        self.assertIn(PROMPT, request.decode())
        self.assertNotIn("blocked-marker", request.decode())

    @unittest.skipUnless(os.getenv("CHANGKE_TEST_AGY_CLI") == "1", "需显式启用本机 agy 离线协议测试")
    def test_agy_plain_text_loopback(self):
        import homework_antigravity as agy
        packet = {"candidates": [{"content": {"role": "model", "parts": [{"text": REPLY}]},
                                  "finishReason": "STOP"}],
                  "usageMetadata": {"promptTokenCount": 32, "candidatesTokenCount": 11, "totalTokenCount": 43}}
        url = self.endpoint(("data: " + json.dumps(packet) + "\r\n\r\n").encode())
        execute = agy._run

        def local(args, root, env, data, timeout, cancel):
            if args[1:] == ["login", "--status"]:
                return b"", b"", 0
            for key in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "http_proxy", "https_proxy", "no_proxy"):
                env.pop(key, None)
            env.update(GEMINI_API_KEY=KEY, HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
                       NO_PROXY="127.0.0.1", GOOGLE_GEMINI_BASE_URL=url)
            if "--model" in args:
                self.assertIn("--disable-slash-commands", args)
                cfg = Path(env["HOME"]) / ".gemini/antigravity-cli"
                cfg.mkdir(exist_ok=True, parents=True)
                (cfg / "settings.json").write_text('{"modelProvider":"gemini"}', encoding="utf-8")
            result = execute(args, root, env, data, min(timeout, 30), cancel)
            self.assertFalse(list((root / "job").iterdir()))
            return result

        with patch.dict(os.environ, CHANGKE_ANTIGRAVITY_BIN=os.environ["CHANGKE_TEST_AGY_BIN"]), \
                patch.object(agy, "_run", side_effect=local):
            raw = engines.annotate(engine="antigravity", model="gemini-4-hydrogen", effort="high",
                                   system=PROMPT, task=TASK)
        self.assertEqual(raw.strip(), REPLY)
        request, = self.calls
        self.assertIn(PROMPT, request.decode())
        self.assertNotIn("实验报告自检清单", request.decode())

    @unittest.skipUnless(os.getenv("CHANGKE_TEST_GEMINI_CLI") == "1", "需显式启用本机 Gemini 离线协议测试")
    def test_gemini_node_preload(self):
        import homework_gemini as gemini
        cmd = gemini._launcher()
        entry = Path(cmd[-1]).resolve()
        self.assertEqual(entry.name, "gemini.js")
        node = cmd[0] if len(cmd) == 2 else shutil.which("node", path=str(Path(cmd[0]).parent)) or shutil.which("node")
        self.assertTrue(node)
        # Reuse the existing deny-all network shim. Change only its synthetic response and markers.
        fixture = Path(__file__).resolve().parent / "fixtures/gemini_offline.cjs"
        source = fixture.read_text(encoding="utf-8")
        shim = self.root / "annotations.cjs"
        shim.write_text(source.replace("JSON.stringify(answer)", json.dumps(REPLY))
                        .replace('includes("测量数据分析")', 'includes("annotations")')
                        .replace('includes("complete")', 'includes("按序号修改选区")'), encoding="utf-8")
        execute = gemini._run

        def offline(args, root, env, payload, timeout, cancel):
            self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", env)
            self.assertIn(env.get("GEMINI_API_KEY"), (None, KEY))
            args = [args[0], "--require", str(shim), *args[1:]]
            result = execute(args, root, env, payload, min(20, timeout), cancel)
            if "--prompt" in args:
                log = Path(env["HOME"]) / "mock.jsonl"
                self.calls.extend(json.loads(line) for line in log.read_text(encoding="utf-8").splitlines())
                self.assertFalse(list((root / "job").iterdir()))
            return result

        with patch.object(gemini, "_run", side_effect=offline), \
                patch.object(gemini, "_launcher", return_value=[node, str(entry)]), \
                patch.object(gemini, "_oauth", side_effect=AssertionError("real auth disabled")):
            raw = engines.annotate(engine="gemini", model="gemini-3.8-flash", effort="medium",
                                   system=PROMPT, task=TASK, api_key=KEY)
        self.assertEqual(raw, REPLY)
        self.assertEqual(self.calls, [dict(model="gemini-3.8-flash", tools=0, level="MEDIUM",
                                           mime="application/json", task=True, system=True)])
