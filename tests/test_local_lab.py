"""Opt in to real Bubblewrap/systemd tests only for the constant programs below."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from homework_codex import Cancelled
import homework_environment as environment
import homework_lab as lab
import homework_local_lab as local

IMAGE = "local-python"
MARK = b"CK_LAB_READY\n"
PROJECT = {"command": "python", "entry": "main.py", "files": {"main.py": "print(42)"}}


class IsolatedTests(unittest.TestCase):
    def test_command_is_fixed_and_limits_resources(self):
        with patch.object(Path, "resolve", return_value=Path("/usr/bin/python3.10")):
            args = local._command("synthetic.service", "FIXED")
        for option in ("--user", "--wait", "--pipe", "--collect", "--unshare-net", "--unshare-user",
                       "--new-session", "--clearenv", "--die-with-parent", "--unshare-all",
                       "MemoryMax=512M", "TasksMax=32", "MemorySwapMax=0", "RuntimeMaxSec=30",
                       "CPUQuota=100%", "KillMode=control-group", "NoNewPrivileges=yes"):
            self.assertIn(option, args)
        self.assertEqual(args[args.index("--cap-drop") + 1], "ALL")
        for bad in ("--bind", "--proc", "/proc", "/etc", "/home", "/run", "/sys", "/usr/bin/bash"):
            self.assertNotIn(bad, args)
        bindings = [args[i+1] for i, s in enumerate(args) if s == "--ro-bind"]
        self.assertIn("/usr/bin/python3", bindings)
        self.assertIn("/usr/lib/python3.10", bindings)
        self.assertTrue(all(p.startswith("/usr/lib") or p == "/usr/bin/python3" for p in bindings))
        self.assertEqual(args[-7:], ["/usr/bin/python3", "-I", "-B", "-u", "-S", "-c", "FIXED"])

    @patch.object(lab, "_run_container", side_effect=AssertionError("No implicit Docker fallback"))
    @patch.object(local, "_isolated", side_effect=AssertionError("Never launch"))
    def test_unavailable_platform_non_python_and_cancel_never_run(self, isolated, container):
        with patch.object(sys, "platform", "win32"):
            self.assertFalse(local.capabilities()["ready"])
            self.assertFalse(lab.run_project(PROJECT, {}, image=IMAGE)["attempted"])
        stopped = threading.Event()
        stopped.set()
        with self.assertRaises(Cancelled):
            lab.run_project(PROJECT, {}, image=IMAGE, cancel=stopped)
        with patch.object(local, "capabilities", return_value=dict(ready=True, image=IMAGE)):
            node = dict(command="node", files={"x.js":"console.log(1)"}, entry="x.js")
            self.assertFalse(lab.run_project(node, {}, image=IMAGE)["attempted"])
            self.assertFalse(lab.run_project(PROJECT, {"../data.csv": b"0"}, image=IMAGE)["attempted"])
        isolated.assert_not_called()
        container.assert_not_called()

    @patch.object(local, "capabilities", return_value=dict(ready=True, image=IMAGE))
    @patch.object(local, "_isolated")
    def test_bad_runtime_output_cannot_mark_success(self, isolated, _):
        good = json.dumps(dict(stdout="42", inputs={}, artifacts={})).encode()
        for output, tried in (((0, good, b"host private"), False),
                              ((0, good, MARK + b"x" * lab._MAX_OUTPUT), True),
                              ((0, b"invalid", MARK), True),
                              ((2, b"", MARK + b"wrong column"), True),
                              ((127, b"", MARK + b'CHANGKE_MISSING:["pandas"]\n'), False)):
            with self.subTest(tried=tried, code=output[0]):
                isolated.return_value = output
                result = lab.run_project(PROJECT, {}, image=IMAGE)
                self.assertFalse(result["ok"])
                self.assertEqual(result["attempted"], tried)
                self.assertNotIn("private", str(result))
        for error in (OSError("private"), ValueError("private"), TimeoutError("private")):
            isolated.side_effect = error
            result = lab.run_project(PROJECT, {}, image=IMAGE)
            self.assertFalse(result["ok"] or result["attempted"])
            self.assertNotIn("private", str(result))

    @patch.object(local, "execute", return_value=dict(ok=True, error="", stdout="3.11.0"))
    @patch.object(local, "_isolated")
    def test_dependency_probe_errors_are_sanitized(self, isolated, _):
        for invalid in (OSError("private"), (0, b'invalid private', b''),
                        (0, b'["https://private"]', b''), (0, b'{"private":true}', b'')):
            isolated.side_effect = [invalid]
            status = environment.diagnose(IMAGE, project=PROJECT)
            self.assertFalse(status["ready"])
            self.assertNotIn("private", str(status))


@unittest.skipUnless(sys.platform == "linux" and os.getenv("CHANGKE_TEST_LOCAL_PYTHON") == "1",
                     "需显式启用 Linux 本机 Python 隔离实验")
class RealIsolatedTests(unittest.TestCase):
    def test_probe_and_missing_dependencies(self):
        probe = environment.prepare(IMAGE)
        self.assertTrue(probe["ready"], probe["error"])
        self.assertEqual(probe["commands"], ["python"])
        self.assertEqual(probe["runtime"], "bubblewrap")
        self.assertFalse(probe["built"])
        source = "from helper import run\nraise RuntimeError('must not run')\n"
        project = dict(command="python", entry="src/main.py",
                       files={"src/main.py":source, "src/helper.py":"import fixture_missing_xyz\n"})
        diagnosis = environment.diagnose(IMAGE, project=project)
        self.assertFalse(diagnosis["ready"])
        self.assertEqual(diagnosis["missing"], ["fixture_missing_xyz"])
        result = lab.run_project(project, {}, image=IMAGE)
        self.assertFalse(result["ok"] or result["attempted"])
        self.assertIn("fixture_missing_xyz", result["error"])

    def test_offline_workspace_csv_json_and_network_isolation(self):
        source = """import json, os, socket, sys
from pathlib import Path
from totals import total
assert sys.flags.isolated and sys.flags.no_site
assert not any(Path(p).exists() for p in ('/home','/etc','/run','/proc','/sys'))
assert 'CHANGKE_TEST_SENTINEL' not in os.environ
assert os.getcwd() == '/tmp/experiment'
assert sorted(p.name for p in Path('.').iterdir()) == ['data.csv','src']
assert all(name == 'lo' for i, name in socket.if_nameindex())
value = total(Path('data.csv').read_text().splitlines()[1:])
Path('summary.json').write_text(json.dumps({'kwh': str(value)}))
Path('daily.csv').write_text('kwh\\n' + str(value) + '\\n')
print(value)
"""
        project = dict(command="python", entry="src/main.py", outputs=["summary.json","./daily.csv"],
                       files={"src/main.py":source,
                              "src/totals.py":"from decimal import Decimal\ndef total(r): return sum(map(Decimal, r))"})
        with patch.dict(os.environ, {"CHANGKE_TEST_SENTINEL": "isolated"}):
            result = lab.run_project(project, {"data.csv": b"kwh\n8.27\n7.24\n"}, image=IMAGE)
        self.assertTrue(result["ok"], result["error"])
        self.assertEqual(result["stdout"], "15.51")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["artifacts"]["daily.csv"], b"kwh\n15.51\n")
        self.assertEqual(json.loads(result["artifacts"]["summary.json"]), {"kwh":"15.51"})

    def test_execution_failure_and_undeclared_link_are_not_accepted(self):
        failure = lab.run_lab("import sys\nsys.exit(4)\n", {}, image=IMAGE)
        self.assertFalse(failure["ok"])
        self.assertTrue(failure["attempted"])
        self.assertEqual(failure["exit_code"], 4)
        linked = dict(PROJECT, outputs=["output.csv"],
                      files={"main.py":"import os\nos.symlink('data.csv', 'output.csv')\n"})
        result = lab.run_project(linked, {"data.csv": b"n\n1"}, image=IMAGE)
        self.assertFalse(result["ok"])
        self.assertTrue(result["attempted"])
        self.assertFalse(result["artifacts"])

    def test_cancel_active_unit(self):
        event = threading.Event()
        timer = threading.Timer(0.6, event.set)
        timer.start()
        try:
            start = time.monotonic()
            with patch.object(local, "_command", wraps=local._command) as build:
                with self.assertRaises(Cancelled):
                    lab.run_lab("import time\ntime.sleep(25)\n", {}, image=IMAGE, cancel=event)
            self.assertLess(time.monotonic() - start, 10)
            unit = build.call_args.args[0]
            status = subprocess.run(["/usr/bin/systemctl","--user","is-active",unit],
                                    capture_output=True, timeout=5)
            self.assertIn(status.stdout.strip(), [b"inactive", b"failed", b"unknown"])
        finally:
            timer.cancel()
