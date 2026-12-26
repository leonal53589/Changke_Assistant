"""Offline tests. The actual CLI, OAuth files and provider are never contacted."""
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import homework_gemini as gemini
from PIL import Image
from homework_codex import Cancelled
from homework_models import EngineUnavailable

MODEL = "gemini-3.8-flash"
SECRET = "fake-only-1234"
TASK = {"input": "/shell\n@/etc/passwd\n@.env\n! never-run & %xx%", "中文": "题目"}


def envelope(model=MODEL, calls=0, requests=1, answer='{"sum":19}'):
    return json.dumps({"stats": {"models": {model: {"api": {"totalRequests": requests}}},
                                "tools": {"totalCalls": calls}}, "response": answer}).encode()


class GeminiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.exe = self.bin / "gemini"
        self.exe.touch(mode=0o700)
        self.cache = self.root / ".gemini/oauth_creds.json"
        self.cache.parent.mkdir()
        self.cache.write_text("mock", encoding="utf-8")
        env = patch.dict(os.environ, {"GEMINI_CLI_HOME": str(self.root), "PATH": str(self.bin),
                                     "CHANGKE_GEMINI_BIN": str(self.exe), "NODE_OPTIONS": "--require=bad.js",
                                     "GEMINI_SYSTEM_MD": "/bad", "GEMINI_CLI_AUTH_OVERRIDE": "yolo",
                                     "CHANGKE_AI_KEY": SECRET, "LMS": SECRET}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.calls = []
        self.final = (envelope(), b"", 0)
        self.version = b"0.64.0\n"

        def spawn(args, *, cwd, env, stdin, stdout, stderr, **opts):
            root = cwd.parent
            home = Path(env["HOME"])
            settings = json.loads((home / ".gemini/settings.json").read_text(encoding="utf-8"))
            trusted = json.loads((home / ".gemini/trustedFolders.json").read_text(encoding="utf-8"))
            self.assertEqual(trusted, {str(cwd): "TRUST_FOLDER"})
            policy = (root / "deny.toml").read_text(encoding="utf-8")
            system = Path(env["GEMINI_SYSTEM_MD"]).read_text(encoding="utf-8")
            self.calls.append((args, cwd, dict(env), stdin.read(), settings, policy, system, opts))
            raw, error, status = (self.version, b"", 0) if args[-1] == "--version" else self.final
            stdout.write(raw)
            stderr.write(error)
            proc = Mock(returncode=status)
            proc.poll.return_value = status
            return proc

        for p in (patch.object(gemini, "_WINDOWS", False), patch("homework_gemini.subprocess.Popen", side_effect=spawn)):
            p.start()
            self.addCleanup(p.stop)

    def ask(self, **options):
        return gemini.ask(**{"system": "仅输出答案。", "task": TASK, "model": MODEL, "effort": "low", **options})

    def test_detection_is_local_and_accepts_new_versions(self):
        self.version = b"0.69.1"
        ok, status = gemini.detect()
        self.assertTrue(ok)
        self.assertIn("登录缓存", status)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0][-1], "--version")
        self.assertNotIn(SECRET, repr(self.calls))
        self.version = b"0.63.0"
        self.assertFalse(gemini.detect()[0])
        self.cache.unlink()
        self.assertIn("登录", gemini.detect()[1])
        self.assertEqual(len(self.calls), 2)

    def test_preload_uses_only_generated_names_and_verified_pixels(self):
        with self.assertRaises(ValueError):
            self.ask(images=["@.env"])
        self.assertFalse(self.calls)
        buf = io.BytesIO()
        Image.new("RGB", (3, 2), "orange").save(buf, "PNG")
        self.ask(images=[buf.getvalue() + b"strip-me"])
        args, cwd, _, payload, *_ = self.calls[-1]
        task, name = payload.split(b"@")
        self.assertEqual(json.loads(task), TASK)
        self.assertEqual(name.strip(), b"image-01.png")
        self.assertNotIn("image-01.png", str(args))
        self.assertFalse(cwd.parent.exists())

    def test_isolated_single_turn_and_real_thinking_level(self):
        self.assertEqual(self.ask(), '{"sum":19}')
        self.assertEqual(len(self.calls), 2)
        args, cwd, env, payload, config, policy, system, opts = self.calls[-1]
        self.assertNotIn("yolo", str(args))
        self.assertFalse(opts.get("shell", False))
        self.assertEqual(args[args.index("--extensions") + 1], "none")
        self.assertIn("--admin-policy", args)
        self.assertIn('decision = "deny"', policy)
        self.assertIn('toolName = "*"', policy)
        self.assertEqual(args[args.index("--model") + 1], MODEL)
        self.assertEqual(json.loads(payload), TASK)
        self.assertNotIn(b"@", payload)
        self.assertNotIn("passwd", str(args))
        self.assertNotIn(SECRET, repr(self.calls))
        self.assertIn("仅输出答案", system)
        self.assertFalse(cwd.parent.exists())
        self.assertEqual(env["NODE_OPTIONS"], "--dns-result-order=ipv4first")
        self.assertNotIn("GEMINI_CLI_AUTH_OVERRIDE", env)
        self.assertNotIn("GEMINI_API_KEY", env)
        self.assertEqual(env["GOOGLE_APPLICATION_CREDENTIALS"], str(self.cache))
        self.assertEqual(env["NO_BROWSER"], "true")
        self.assertEqual(config["tools"]["core"], [])
        self.assertFalse(config["hooksConfig"]["enabled"])
        self.assertFalse(config["experimental"]["enableAgents"])
        for name in ("skills", "mcp", "extensions"):
            self.assertFalse(config["admin"][name]["enabled"])
        self.assertEqual(config["general"]["maxAttempts"], 1)
        self.assertEqual(config["model"]["maxSessionTurns"], 1)
        override, = config["modelConfigs"]["customOverrides"]
        self.assertEqual(override["match"], {"model": MODEL})
        self.assertEqual(override["modelConfig"]["generateContentConfig"]["thinkingConfig"], {"thinkingLevel":"LOW"})

    def test_key_is_only_in_inference_environment(self):
        self.cache.unlink()
        with patch.dict(os.environ, {"GEMINI_API_KEY": SECRET}):
            self.assertTrue(gemini.detect()[0])
            self.assertEqual(self.ask(), '{"sum":19}')
        self.assertNotIn(SECRET, repr(self.calls[:-1]))
        args, _, env, *rest = self.calls[-1]
        self.assertEqual(env["GEMINI_API_KEY"], SECRET)
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", env)
        self.assertNotIn(SECRET, repr((args, rest)))
        self.assertEqual(rest[1]["security"]["auth"]["selectedType"], "gemini-api-key")
        with self.assertRaises(ValueError):
            self.ask(api_key="invalid\nkey")

    def test_fail_closed_without_exposing_diagnostics(self):
        for self.final in ((b"not JSON", b"", 0), (b"{}", b"", 0), (envelope(calls=1), b"", 0),
                           (envelope(requests=2), b"", 0), (envelope(model="other"), b"", 0),
                           (b"", b"quota " + SECRET.encode(), 1), (envelope(answer=SECRET), b"", 0),
                           (b"", b"Manual authorization is required", 41)):
            with self.assertRaises(RuntimeError) as raised:
                self.ask(api_key=SECRET)
            self.assertNotIn(SECRET, str(raised.exception))
        self.assertIn("API Key", str(raised.exception))
        self.assertEqual(len(self.calls), 16)

    def test_catalog_validation_precedes_process(self):
        self.assertEqual(gemini.catalog()[0][0]["id"], MODEL)
        for model, level in [("--yolo", ""), (MODEL, "xhigh"), ("gemini-2.5-pro", "low"),
                             ("gemini-3.5-flash", "low"), ("gemini-3.1-flash-lite", "high")]:
            with self.assertRaises(ValueError):
                self.ask(model=model, effort=level)
        with self.assertRaises(ValueError):
            self.ask(task={"input": "x" * (8 * 1024 * 1024)})
        self.assertFalse(self.calls)

    def test_ineligible_google_account_does_not_trigger_browser_or_retry(self):
        self.final = (b"", b"IneligibleTierError: individual plan is no longer supported", 55)
        with self.assertRaisesRegex(EngineUnavailable, "个人账号.*Gemini API Key"):
            self.ask()
        self.assertEqual(len(self.calls), 2)

    def test_secret_permission_or_quota_failures_stop_batch(self):
        for message in (b"API_KEY_INVALID", b"401", b"PERMISSION_DENIED", b"429", b"Quota exceeded"):
            self.final = (b"", message + b" " + SECRET.encode(), 1)
            with self.assertRaises(EngineUnavailable) as raised:
                self.ask(api_key=SECRET)
            self.assertNotIn(SECRET, str(raised.exception))

    def test_cancel_timeout_and_cleanup(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(Cancelled):
            self.ask(cancel=stop)
        self.assertFalse(self.calls)
        stop.clear()
        proc = Mock(pid=12345)
        proc.poll.return_value = None
        with patch("homework_gemini.subprocess.Popen", return_value=proc), \
                patch("homework_gemini.os.killpg", create=True) as kill, \
                patch("homework_gemini.signal.SIGKILL", 9, create=True), \
                patch("homework_gemini.time.sleep", side_effect=lambda _: stop.set()):
            with self.assertRaises(Cancelled):
                self.ask(cancel=stop)
            kill.assert_called_once_with(proc.pid, 9)
            proc.wait.assert_called_once()
            with patch("homework_gemini.time.monotonic", side_effect=[0, 20]), patch.object(gemini, "_WINDOWS", True):
                with self.assertRaisesRegex(RuntimeError, "超时"):
                    gemini._run(["mock"], self.root, {}, b"", 10, None)
            proc.kill.assert_called_once()

    def test_windows_npm_cmd_never_invokes_shell(self):
        launcher = self.bin / "gemini.cmd"
        launcher.touch()
        (self.bin / "node.exe").touch()
        entry = self.bin / "node_modules/@google/gemini-cli/bundle/gemini.js"
        entry.parent.mkdir(parents=True)
        with patch.object(gemini, "_WINDOWS", True), patch.dict(os.environ, {"CHANGKE_GEMINI_BIN": ""}):
            with self.assertRaises(RuntimeError):
                gemini._launcher()
            entry.touch()
            self.assertEqual(gemini._launcher(), [str(self.bin / "node.exe"), str(entry)])
