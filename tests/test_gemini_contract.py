"""Opt-in local Gemini CLI + fake provider. No OAuth or external network."""
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

import homework_engines
import homework_gemini as gemini


@unittest.skipUnless(os.getenv("CHANGKE_TEST_GEMINI_CLI") == "1", "需要显式启用本机 CLI 离线验证")
class GeminiContractTest(unittest.TestCase):
    def test_cli_request_and_word_round_trip(self):
        # Invoke Node directly so a native launcher cannot ignore the preload.
        cmd = gemini._launcher()
        entry = Path(cmd[-1]).resolve()
        self.assertEqual(entry.name, "gemini.js", "请使用 npm 安装的 Gemini CLI")
        node = cmd[0] if len(cmd) == 2 else shutil.which("node", path=str(Path(cmd[0]).parent)) or shutil.which("node")
        self.assertTrue(node)
        fixture = Path(__file__).resolve().parent / "fixtures/gemini_offline.cjs"
        requests = []
        execute = gemini._run

        def offline(args, root, env, payload, timeout, cancel):
            self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", env)
            self.assertIn(env.get("GEMINI_API_KEY"), (None, "fake-cli-test-key"))
            args = [args[0], "--require", str(fixture), *args[1:]]
            result = execute(args, root, env, payload, min(20, timeout), cancel)
            if "--prompt" in args:
                log = Path(env["HOME"]) / "mock.jsonl"
                requests.extend(json.loads(line) for line in log.read_text(encoding="utf-8").splitlines())
            return result

        with patch.object(gemini, "_run", side_effect=offline), \
                patch.object(gemini, "_launcher", return_value=[node, str(entry)]), \
                patch.object(gemini, "_oauth", side_effect=AssertionError("real auth disabled")):
            for row in gemini.catalog()[0]:
                for level in row["efforts"]:
                    with self.subTest(model=row["id"], effort=level):
                        requests.clear()
                        note = homework_engines.test_engine("gemini", model=row["id"], effort=level, api_key="fake-cli-test-key")
                        self.assertIn("平均值 5，极差 6", note)
                        self.assertEqual(requests, [dict(model=row["id"], tools=0, level=level.upper(),
                                                         mime="application/json", task=True, system=True)])
