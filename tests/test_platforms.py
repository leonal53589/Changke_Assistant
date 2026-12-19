"""Offline launch tests. No real WebView, login, Codex command or model."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import auth
import config
import gui_app
import homework_codex as codex
import homework_materials as materials
import homework_models
from reportlab.pdfgen.canvas import Canvas


class Platforms(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="路径 中文 & %TEMP% ! ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_config_overrides_and_old_files(self):
        legacy = self.root / ".auth_state.json"
        legacy.write_text("unchanged")
        sentinel = self.root / ".perm_test_probe"
        sentinel.write_text("preserve")
        self.assertTrue(config.is_directory_writable(self.root))
        self.assertEqual(sentinel.read_text(), "preserve")
        other = self.root / "data"
        downloads = self.root / "资料"
        with (patch.object(config, "PROJECT_ROOT", self.root), patch.object(config, "APP_DATA_DIR", other),
              patch.dict(os.environ, CHANGKE_DATA_DIR=str(other), CHANGKE_DOWNLOAD_DIR=str(downloads))):
            self.assertEqual(config.get_app_data_dir(), other)
            self.assertEqual(config.get_auth_state_file(), other / ".auth_state.json")
            self.assertEqual(config.get_default_download_dir(), downloads)
            os.environ.pop("CHANGKE_DATA_DIR")
            self.assertEqual(config.get_auth_state_file(), legacy)
            self.assertEqual(legacy.read_text(), "unchanged")

    def test_desktop_uri_renderer_and_default_mode(self):
        (self.root / "gui").mkdir()
        html = self.root / "gui/index.html"
        html.touch()
        for system, engine in (("Windows", "edgechromium"), ("Linux", "gtk")):
            with (self.subTest(system=system), patch.object(sys, "argv", ["gui_app.py"]),
                  patch.object(sys, "_MEIPASS", str(self.root), create=True),
                  patch("platform.system", return_value=system), patch("gui_app._require_webview2"),
                  patch("gui_app._streams"), patch("gui_bridge.JSApi") as api,
                  patch("webview.create_window") as window, patch("webview.start") as start):
                gui_app.main()
                api.assert_called_once_with(live=False)
                self.assertEqual(window.call_args.kwargs["url"], html.as_uri())
                start.assert_called_once_with(debug=False, gui=engine)

    def test_browser_path_and_fallback(self):
        chromium = Mock()
        chrome = str(self.root / "chrome.exe")
        with patch("auth.get_chrome_executable", return_value=chrome):
            auth._launch_browser(chromium)
            chromium.launch.assert_called_once_with(headless=False, executable_path=chrome)
        chromium.reset_mock()
        with patch("auth.get_chrome_executable", return_value=None), patch("auth.sys.platform", "win32"):
            chromium.launch.side_effect = [auth.PlaywrightError("private"), "ok"]
            self.assertEqual(auth._launch_browser(chromium), "ok")
            self.assertEqual(chromium.launch.call_args_list[0].kwargs, {"headless": False, "channel": "msedge"})
            chromium.launch.side_effect = auth.PlaywrightError("private")
            with self.assertRaisesRegex(RuntimeError, "Chrome") as error:
                auth._launch_browser(chromium)
            self.assertNotIn("private", str(error.exception))

    def test_pdf_unicode_path(self):
        pdf = self.root / "文字 测试.pdf"
        canvas = Canvas(str(pdf))
        canvas.drawString(30, 30, "Changke PDF")
        canvas.save()
        if sys.platform == "win32":
            with patch.dict(os.environ, PATH=""):
                self.assertIn("Changke PDF", materials._read(pdf, ".pdf"))
        elif shutil.which("pdftotext"):
            self.assertIn("Changke PDF", materials._read(pdf, ".pdf"))
        else:
            self.skipTest("pdftotext is optional for source installations")

    @patch.object(codex, "_WINDOWS", True)
    def test_cmd_must_be_npm_and_never_passed_to_shell(self):
        shim = self.root / "codex.cmd"
        shim.write_text("@exit /b 77")
        with patch.dict(os.environ, CHANGKE_CODEX_BIN="", PATH=".;" + str(self.root)):
            self.assertEqual(codex._executable(), str(shim))
            with self.assertRaisesRegex(RuntimeError, "npm"):
                codex._launcher(str(shim))
            os.environ["CHANGKE_CODEX_BIN"] = str(self.root / "codex.bat")
            (self.root / "codex.bat").touch()
            with self.assertRaises(RuntimeError):
                codex._executable()

    @patch.object(codex, "_WINDOWS", True)
    def test_explicit_windows_conda_is_read_only_and_narrow(self):
        root = self.root / "Conda 环境"
        with patch.dict(os.environ, CHANGKE_CODEX_PYTHON_ENV=str(root)):
            with self.assertRaises(ValueError):
                codex._python_runtime()
            for name in ("Lib", "Library/bin", "DLLs", "conda-meta"):
                (root / name).mkdir(parents=True)
            for name in ("python.exe", "python312.dll", "vcruntime140.dll", "private.txt"):
                (root / name).touch()
            runtime = codex._python_runtime()
            self.assertEqual(runtime[0], root / "python.exe")
            self.assertEqual(set(runtime), {root / name for name in (
                "Lib", "DLLs", "Library/bin", "python.exe", "python312.dll", "vcruntime140.dll")})
            args = codex._command("codex.exe", self.root / "job", self.root / "schema", "", "", runtime)
            permissions = next(v for v in args if v.startswith("permissions.changke.filesystem="))
            self.assertNotIn(json.dumps(str(root), ensure_ascii=False) + "=", permissions)
            for path in runtime:
                self.assertIn(json.dumps(str(path), ensure_ascii=False) + '="read"', permissions)

    @patch.object(codex, "_WINDOWS", True)
    def test_native_npm_executable_avoids_command_wrappers(self):
        binary = self.root / ("node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/"
                              "vendor/x86_64-pc-windows-msvc/bin/codex.exe")
        binary.parent.mkdir(parents=True)
        binary.touch()
        with patch.dict(os.environ, PROCESSOR_ARCHITECTURE="AMD64", PROCESSOR_ARCHITEW6432=""):
            self.assertEqual(codex._launcher(str(self.root / "codex.cmd")), [str(binary)])

    @patch.object(codex, "_WINDOWS", True)
    def test_npm_arguments_are_preserved_through_real_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required to test the npm fixture")
        shim = self.root / "codex.cmd"
        shim.write_text("@exit /b 77")
        entry = self.root / "node_modules/@openai/codex/bin/codex.js"
        entry.parent.mkdir(parents=True)
        entry.write_text('console.log(JSON.stringify(process.argv.slice(2)))')
        with patch.object(codex, "_win_find", return_value=Path(node)):
            argv = codex._command(str(shim), self.root, self.root / "schema.json", "model-demo", "mid")
        self.assertEqual(argv[:2], [node, str(entry)])
        self.assertNotIn(str(shim), argv)
        self.assertIn('windows.sandbox="elevated"', argv)
        self.assertIn('permissions.changke.network.enabled=false', argv)
        self.assertIn('features.prefer_mxc=true', argv)
        self.assertIn('model_reasoning_effort="medium"', argv)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)
        permissions = next(v for v in argv if v.startswith("permissions.changke.filesystem="))
        self.assertIn(json.dumps(str(self.root), ensure_ascii=False) + '="write"', permissions)
        result = subprocess.run(argv, cwd=self.root, env=codex._env(str(shim)), stdin=subprocess.DEVNULL,
                                capture_output=True, creationflags=codex._NO_WINDOW, check=True, timeout=10)
        self.assertEqual(json.loads(result.stdout), argv[2:])

    @patch.object(codex, "_WINDOWS", True)
    def test_detection_and_catalog_use_same_launcher(self):
        with (patch.object(codex, "_executable", return_value="codex.cmd"),
              patch.object(codex, "_launcher", return_value=["node.exe", "codex.js"]),
              patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"[]")) as run):
            codex.detect()
            homework_models.catalog()
            self.assertEqual(run.call_count, 3)
            for call in run.call_args_list:
                self.assertEqual(call.args[0][:2], ["node.exe", "codex.js"])
                self.assertFalse(call.kwargs.get("shell"))
                self.assertEqual(call.kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))

    @patch.object(codex, "_WINDOWS", True)
    def test_no_unrestricted_retry_on_windows_sandbox_error(self):
        events = codex._Events(lambda _: None)
        events.consume(b'{"type":"turn.failed","message":"sandbox init failed: private"}')
        with self.assertRaisesRegex(RuntimeError, "Windows") as error:
            events.result(1)
        self.assertNotIn("private", str(error.exception))
