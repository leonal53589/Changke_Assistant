"""Per-account accounting and provider payload parsing with synthetic responses only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import requests

import homework_ai
import homework_codex
import homework_deepseek
import homework_gemini
import homework_usage as usage
from homework_lms import Assignment
from homework_service import HomeworkService
import main


def response(usage_data, status=200, finish="stop", answer="{}"):
    packet = requests.Response()
    packet.status_code = status
    packet._content = json.dumps({"usage": usage_data, "choices": [
        {"message": {"content": answer}, "finish_reason": finish}]}).encode()
    return packet


def report():
    return response(dict(prompt_tokens=500, completion_tokens=250), answer=json.dumps(dict(
        complete=True, checks=[], files=[dict(name="统计.docx", content="平均值=5\n极差=6")], zip="")))


class UsageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.index = self.root / ".usage.json"
        self.task = "1-2"
        self.model = "deepseek-flash"

    def test_account_task_model_and_current_price(self):
        other = self.root / "other"
        other.mkdir()
        with usage.track(self.root, self.task):
            with usage.request("api", self.model) as m:
                m.report(100_000, 10_000)
            with usage.track(other, self.task), usage.request("api", self.model) as m:
                m.report(1, 2)
            with usage.request("deepseek", self.model) as m:
                m.report(20_000, 10_000)
        with usage.track(self.root, "1-3"), usage.request("api", self.model) as m:
            m.openai(dict(prompt_tokens=100, completion_tokens=50, total_tokens=150))
        with usage.request("api", "not-tracked") as m:
            m.report(1, 2)
        stats = usage.summary(self.root)
        self.assertEqual((stats["calls"], stats["unpriced_calls"], stats["unknown_calls"]), (3, 3, 0))
        self.assertEqual((len(stats["tasks"]), len(stats["models"])), (2, 2))
        self.assertEqual(usage.summary(other)["input_tokens"], 1)
        stats = usage.set_price(self.root, "api", self.model, "2", "8.00")
        self.assertEqual(stats["cost"], 0.2806)
        self.assertEqual(stats["unpriced_calls"], 1)
        selected = usage.summary(self.root, self.task)
        self.assertEqual((selected["input_tokens"], selected["output_tokens"]), (120_000, 20_000))
        self.assertEqual((selected["cost"], selected["tasks"][0]["cost"]), (0.28, 0.28))
        stats = usage.set_price(self.root, "api", self.model, 1, 1)
        self.assertEqual(stats["cost"], 0.11015)
        stats = usage.set_price(self.root, "api", self.model, "", "")
        self.assertEqual(stats["unpriced_calls"], 3)
        self.assertIsNone(stats["models"][0]["input_price"])

    def test_unknown_interruption_actual_zero_and_precise_estimate(self):
        usage.set_price(self.root, "codex", "", "0.000001", 0)
        with usage.track(self.root, self.task):
            with usage.request("codex", "") as m:
                self.assertEqual(usage.summary(self.root)["unknown_calls"], 1)
                m.report(1, 0)
            with self.assertRaisesRegex(RuntimeError, "cancelled"), usage.request("codex", ""):
                raise RuntimeError("cancelled")
            for pair in ((False, 1), ("5", 4), (None, 6), (2, -4), (3, 10**13), (0, 0)):
                with usage.request("codex", "") as m:
                    m.report(*pair)
        stats = usage.summary(self.root)
        self.assertEqual(stats["cost"], 1e-12)
        self.assertEqual((stats["calls"], stats["unknown_calls"], stats["unpriced_calls"]), (8, 6, 0))
        self.assertEqual((stats["input_tokens"], stats["output_tokens"]), (1, 0))

    def test_only_valid_public_model_and_price_data_saved(self):
        for price in ("-1", 1000001, float("inf"), "1e20", "0.0000001", "nan", "", True, {}):
            with self.subTest(price=price), self.assertRaises(ValueError):
                usage.set_price(self.root, "api", "r1:small", price, "1")
        for model in ("../../private", "sk-fake-token", "name/sk-test", "https://invalid", "", []):
            with self.subTest(model=model), self.assertRaises(ValueError):
                usage.set_price(self.root, "api", model, 1, 1)
        self.assertFalse(self.index.exists())
        stats = usage.set_price(self.root, "api", "vendor/r1:small", 2, 0)
        self.assertEqual(stats["models"][0]["input_price"], 2)
        self.assertEqual(stats["models"][0]["calls"], 0)
        self.assertEqual(stats["tasks"], [])

    def test_concurrent_reservations_and_price_updates_merge(self):
        def run(i):
            if i % 4 == 0:
                usage.set_price(self.root, "api", "model", 2, 6)
            with usage.track(self.root, "9-" + str(i % 2)), usage.request("api", "model") as m:
                if i % 3:
                    m.report(100, 200)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(run, range(18)))
        stats = usage.summary(self.root)
        self.assertFalse(stats["warning"])
        self.assertEqual((stats["calls"], stats["unknown_calls"]), (18, 6))
        self.assertEqual((stats["input_tokens"], stats["output_tokens"]), (1200, 2400))
        self.assertEqual([r["calls"] for r in stats["tasks"]], [9, 9])
        self.assertEqual(stats["cost"], 0.0168)

    def test_reject_links_or_corruption_without_triggering_provider_retry(self):
        other = self.root / "unrelated"
        other.write_text("keep", encoding="ascii")
        self.index.hardlink_to(other)
        for tamper in (False, True):
            if tamper:
                self.index.unlink()
                self.index.write_text('{"rows":[{"private":"sensitive"}],"prices":[]}', encoding="ascii")
            before = self.index.read_bytes()
            with usage.track(self.root, self.task), usage.request("api", "model") as m:
                m.report(50, 40)
            self.assertEqual(self.index.read_bytes(), before)
            self.assertEqual(other.read_text(), "keep")
            stats = usage.summary(self.root)
            self.assertTrue(stats["warning"])
            self.assertNotIn("sensitive", json.dumps(stats))
            with self.assertRaises(ValueError):
                usage.set_price(self.root, "api", "model", 1, 1)

    @patch("requests.Session.send")
    def test_deepseek_usage_including_truncation_failure_and_connection_loss(self, send):
        data = dict(prompt_tokens=55, completion_tokens=10, total_tokens=65, private="hidden")
        send.side_effect = [response(data), response(data, finish="length"), response(data, status=429),
                            requests.ConnectionError("hidden"), response(None)]
        base = dict(system="hidden", task={"hidden": "hidden"}, model=self.model, effort="high")
        with usage.track(self.root, self.task):
            with self.assertRaises(ValueError):
                homework_deepseek.ask(api_key="", **base)
            base["api_key"] = "hidden-token"
            self.assertEqual(homework_deepseek.ask(**base), "{}")
            for _ in range(3):
                with self.assertRaises(RuntimeError):
                    homework_deepseek.ask(**base)
            self.assertEqual(homework_deepseek.ask(**base), "{}")
        self.assertEqual(send.call_count, 5)
        stats = usage.summary(self.root)
        self.assertEqual((stats["calls"], stats["unknown_calls"]), (5, 2))
        self.assertEqual((stats["input_tokens"], stats["output_tokens"]), (165, 30))
        self.assertNotIn("hidden", self.index.read_text())

    @patch("requests.Session.send")
    def test_api_accumulates_plan_repair_and_report(self, send):
        def answer(data, count):
            return response(dict(input_tokens=count, output_tokens=10), answer=json.dumps(data))

        send.side_effect = [answer({"python": "print(missing)"}, 100), answer({"python": "print(5)"}, 200),
                            answer({"complete": True, "checks": [], "files": [
                                {"name": "结果.txt", "content": "5"}]}, 300)]
        results = [dict(ok=False, stdout="", exit_code=1, error="NameError"),
                   dict(ok=True, stdout="5", exit_code=0, error="")]
        with patch.dict(os.environ, {"CHANGKE_AI_BASE_URL": "http://127.0.0.1:8080/v1"}, clear=True), \
                patch("homework_ai.run_lab", side_effect=results), usage.track(self.root, self.task):
            homework_ai.generate(title="练习", course="示例", description="进行计算", materials=[],
                                 context="", output=self.root, model="small", image="test:1", repairs=1)
        self.assertEqual(send.call_count, 3)
        stats = usage.summary(self.root)
        self.assertEqual((stats["input_tokens"], stats["output_tokens"]), (600, 30))

    def test_codex_reader_thread_and_failed_turn(self):
        cli = homework_codex
        with patch.object(cli, "_executable", return_value="fake"), patch.object(cli, "_command"), \
                patch.object(cli, "_python_runtime", return_value=None), patch.object(cli, "_env", return_value={}), \
                patch.object(cli.subprocess, "Popen") as spawn, usage.track(self.root, self.task):
            buf = json.dumps(dict(type="turn.failed", usage=dict(input_tokens=10, output_tokens=2))).encode()
            spawn.return_value = Mock(stdout=io.BytesIO(buf), returncode=1)
            spawn.return_value.poll.return_value = 1
            with self.assertRaises(RuntimeError):
                cli._run(self.root, self.root / "schema", "", lambda msg: None, threading.Event(), "m", "")
        stats = usage.summary(self.root)
        self.assertEqual((stats["calls"], stats["input_tokens"], stats["output_tokens"]), (1, 10, 2))

    def test_gemini_cached_prompt_and_reasoning(self):
        tokens = dict(prompt=30, input=25, cached=5, candidates=10, thoughts=8)
        models = {"m": {"api": {"totalRequests": 1}, "tokens": tokens}}
        raw = json.dumps(dict(stats=dict(models=models, tools={"totalCalls": 0}), response="{}")).encode()
        with usage.track(self.root, self.task):
            with usage.request("gemini", "m") as m:
                self.assertEqual(homework_gemini._answer(raw, b"", 0, "m", meter=m), "{}")
            with self.assertRaises(RuntimeError), usage.request("gemini", "m") as m:
                homework_gemini._answer(raw, b"", 1, "m", meter=m)
        stats = usage.summary(self.root)
        self.assertEqual((stats["calls"], stats["input_tokens"], stats["output_tokens"]), (2, 60, 36))

    @patch("homework_service.homework_antigravity.detect", return_value=(False, "offline"))
    @patch("homework_service.homework_codex.detect", return_value=(False, "offline"))
    @patch("homework_service.homework_gemini.detect", return_value=(False, "offline"))
    @patch("homework_service.HomeworkLMS")
    @patch("requests.Session.send")
    @patch.dict(os.environ, {"CHANGKE_AI_BASE_URL": "http://localhost:8888/v1", "CHANGKE_AI_MODEL": "demo"},
                clear=True)
    def test_desktop_task_and_probe_usage_persist_independently(self, send, lms, *_):
        api = lms.return_value
        api.account.return_value = 7
        api.todos.return_value = [Assignment(1, 2, "示例", "统计作业", "homework", "", "计算")]
        api.courseware.return_value = []
        api.detail.side_effect = lambda task: task
        send.side_effect = [report(), report()]
        service = HomeworkService(None, 7, directory=self.root)
        self.addCleanup(service.close)

        def act(*args):
            self.assertTrue(service.action(*args)["success"])
            worker = service._worker
            if worker:
                worker.join(timeout=5)
            state = service.state()
            self.assertFalse(state["busy"])
            self.assertFalse(state["error"], state["error"])
            return state

        self.assertFalse(service.action("usage_price", feedback="{}")["success"])
        payload = dict(engine="api", model="demo", input_price="2", output_price="10")
        act("usage_price", "", "", json.dumps(payload))
        send.assert_not_called()
        stats = act("test_engine")["usage"]
        self.assertEqual((stats["tasks"][0]["task_id"], stats["cost"]), ("probe", 0.0035))
        api.account.assert_not_called()
        item = act("sync")["tasks"][0]
        stats = act("generate", item["id"], item["version"])["usage"]
        self.assertEqual(send.call_count, 2)
        self.assertEqual((stats["calls"], stats["cost"]), (2, 0.007))
        self.assertEqual({t["task_id"] for t in stats["tasks"]}, {"probe", self.task})
        self.assertEqual(stats, usage.summary(service.workflow.root))
        self.assertNotIn("input_price", service.workflow.index.read_text(encoding="utf-8"))
        self.assertEqual(service.state()["usage"], stats)
        self.assertEqual(send.call_count, 2)
        api.submissions.assert_not_called()

    def invoke(self, *args, code=0):
        with patch("main.get_authenticated_session", side_effect=AssertionError("unexpected LMS login")), \
                patch.object(sys, "argv", ["main.py", "--dir", str(self.root), "--json", *args]), \
                redirect_stdout(io.StringIO()) as output:
            if code:
                with self.assertRaises(SystemExit) as exit_code:
                    main.main()
                self.assertEqual(exit_code.exception.code, code)
            else:
                main.main()
        self.assertNotIn(str(self.root), output.getvalue())
        data = json.loads(output.getvalue())
        self.assertEqual(data["ok"], not code)
        return data

    def test_cli_account_and_task_filter_and_validation(self):
        folder = self.root / "待办作业" / "7"
        folder.mkdir(parents=True)
        self.assertEqual(self.invoke("--usage")["usage"]["calls"], 0)
        self.assertFalse(list(folder.iterdir()))
        (folder.parent / "8").mkdir()
        self.assertEqual(self.invoke("--usage", code=1)["error"], "account_required")
        self.assertEqual(self.invoke("--usage", "1-99", "--account", "7", code=1)["error"], "usage_not_found")
        for args in (("--usage", "--engine", "api"), ("--usage", "--relogin"),
                     ("--usage", "--input-price", "1"), ("--status", "--clear-price"),
                     ("--usage", "1-2", "--engine", "codex", "--clear-price")):
            self.assertEqual(self.invoke(*args, code=2)["error"], "invalid_arguments")
        with usage.track(folder, self.task), usage.request("deepseek", self.model) as meter:
            meter.report(10_000, 100)
        key = ("--usage", "--account", "7", "--engine", "deepseek", "--model", self.model)
        summary = self.invoke(*key, "--input-price", "1.5", "--output-price", "15")["usage"]
        self.assertEqual(summary["cost"], 0.0165)
        self.assertEqual(summary, self.invoke("--usage", self.task, "--account", "7")["usage"])
        self.assertEqual(self.invoke(*key, "--clear-price")["usage"]["unpriced_calls"], 1)

    @patch("requests.Session.send")
    @patch.dict(os.environ, {"CHANGKE_AI_BASE_URL": "http://localhost:8888/v1"}, clear=True)
    def test_cli_probe_only_records_with_explicit_account(self, send):
        send.side_effect = [report(), report()]
        folder = self.root / "待办作业" / "7"
        folder.mkdir(parents=True)
        args = ("--test-engine", "--engine", "api", "--model", "demo")
        self.invoke(*args)
        self.assertFalse(list(folder.iterdir()))
        self.invoke(*args, "--account", "7")
        self.assertEqual(self.invoke("--usage", "probe")["usage"]["input_tokens"], 500)
        self.assertEqual(send.call_count, 2)
