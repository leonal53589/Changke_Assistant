"""Container invocation is always mocked, including on machines with Docker."""
import ast
import base64
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from PIL import Image

from homework_codex import Cancelled
from homework_lab import (_PROJECT, _result, _wait, lab_capabilities, lab_inputs, run_lab,
                          run_project, validate_image, validate_project)


class TestLab(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "linux", "容器内的文件协议使用 Linux 文件标志")
    def test_bootstrap_with_only_fixed_fixture_scripts_and_synthetic_csv(self):
        # The two constant strings below are the entire test program. This never
        # invokes user submissions, a model, a container service or a network.
        project = dict(command="python", entry="src/statistics.py", outputs=["summary.csv"],
                       files={"src/helper.py": "def total(values):\n    return sum(map(int, values))\n",
                              "src/statistics.py": (
                                  "from helper import total\n"
                                  "from pathlib import Path\n"
                                  "s = total(Path('data.csv').read_text().split(','))\n"
                                  "Path('summary.csv').write_text(f'total\\n{s}\\n')\n"
                                  "print(s)\n")})
        raw = b"1,2,3"
        files = {"data.csv": raw}
        validate_project(project, files)
        hashes = {"data.csv": sha256(raw).hexdigest()}
        for valid in (True, False):
            task = dict(project=project, files={"data.csv":base64.b64encode(raw).decode()},
                        hashes=hashes if valid else {"data.csv":"0" * 64})
            with self.subTest(valid=valid), tempfile.TemporaryDirectory() as root:
                proc = subprocess.run([sys.executable, "-I", "-B", "-c", _PROJECT], cwd=root, env={"HOME":root},
                                      input=json.dumps(task).encode(), capture_output=True, timeout=10)
                if valid:
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(_result(proc.stdout, project, hashes), ("6", {"summary.csv": b"total\n6\n"}))
                else:
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn("实验输入校验失败", proc.stderr.decode())
                    self.assertFalse((Path(root) / "experiment/summary.csv").exists())

    def test_lab_never_gets_an_unfiltered_personal_workbook(self):
        with tempfile.TemporaryDirectory() as root:
            personal = Path(root) / "个人材料" / ("a" * 32) / "data.xlsx"
            personal.parent.mkdir(parents=True)
            personal.write_bytes(b"hidden")
            draft = Path(root) / "交付" / "draft" / "files.zip"
            draft.parent.mkdir(parents=True)
            with ZipFile(draft, "w") as z:
                z.writestr("data.xlsx", b"private")
                z.writestr("data.csv", b"1,2")
            self.assertEqual(lab_inputs([personal, draft]), {"data.csv": b"1,2"})

    def test_lab_only_reads_data(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            (folder / "data.csv").write_bytes(b"1,2")
            (folder / "hidden.py").write_text("print(1)")
            (folder / ".auth_state.json").write_text("{}")
            (folder / "link.csv").symlink_to(folder / "data.csv")
            with ZipFile(folder / "input.zip", "w") as z:
                z.writestr("dir/notes.txt", "ok")
                z.writestr("dir/run.py", "print(2)")
                z.writestr("../bad.csv", "bad")
                z.writestr(".secret.txt", "secret")
            self.assertEqual(lab_inputs(list(folder.iterdir())), {"data.csv": b"1,2", "notes.txt": b"ok"})

    @patch("homework_lab.subprocess.Popen")
    def test_disabled_or_bad_image_no_process(self, popen):
        for image in ("", "--privileged", "bad image"):
            with patch.dict(os.environ, {"CHANGKE_LAB_IMAGE": image}):
                self.assertFalse(run_lab("print(1)", {})["ok"])
        popen.assert_not_called()

    def test_same_name_data_cannot_be_partially_loaded(self):
        with tempfile.TemporaryDirectory() as root:
            first, second = Path(root) / "data.csv", Path(root) / "other" / "data.csv"
            first.write_bytes(b"1")
            second.parent.mkdir()
            second.write_bytes(b"2")
            with patch("homework_lab._MAX_DATA", 1), self.assertRaisesRegex(ValueError, "同名数据"):
                lab_inputs([first, second])

    def simulate(self, engine="docker", code=0, stdout=b"3", stderr=b"", timeout=False,
                 project=None, platform="linux"):
        process = MagicMock()
        process.stdout = io.BytesIO(stdout)
        process.stderr = io.BytesIO(stderr)
        process.wait.return_value = code
        if timeout:
            process.wait.side_effect = subprocess.TimeoutExpired(engine, 30)
        env = {"CHANGKE_LAB_IMAGE": "student-python:v1", "CHANGKE_AI_KEY": "secret",
               "DOCKER_HOST": "tcp://remote", "PATH": "/usr/bin"}

        def start(cmd, **kwargs):
            self.command = cmd
            self.input = json.load(kwargs["stdin"])
            self.assertNotIn("secret", str(kwargs["env"]))
            self.assertNotIn("DOCKER_HOST", kwargs["env"])
            self.assertNotIn("shell", kwargs)
            return MagicMock(__enter__=MagicMock(return_value=process))

        with (patch.dict(os.environ, env, clear=True),
              patch("homework_lab.sys.platform", platform),
              patch("homework_lab.shutil.which", side_effect=lambda e: str(Path("/usr/bin", e).absolute())
                    if e == engine else None),
              patch("homework_lab.subprocess.run") as cleanup,
              patch("homework_lab.subprocess.Popen", side_effect=start)):
            data = {"sample.csv": b"1,2"}
            result = (run_project(project, data, image="configured:v1") if project is not None
                      else run_lab("print(1+2)", data))
            ast.parse(self.command[-1])
            if timeout or (project is None and len(stdout) > 16384):
                process.kill.assert_called()
            name = self.command[self.command.index("--name") + 1]
            self.assertEqual(cleanup.call_args.args[0][-3:], ["rm", "--force", name])
            return result

    def test_local_container_restrictions(self):
        for engine in ("docker", "podman"):
            result = self.simulate(engine=engine)
            self.assertTrue(result["ok"])
            self.assertTrue(result["attempted"])
            self.assertEqual(result["exit_code"], 0)
            self.assertEqual(result["stdout"], "3")
            self.assertIn("--host=unix:///var/run/docker.sock" if engine == "docker" else "--remote=false",
                          self.command)
            for option in ("--pull=never", "--network=none", "--read-only", "--user=65534:65534",
                           "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=32",
                           "--cpus=1", "--memory=512m", "--entrypoint=python3"):
                self.assertIn(option, self.command)
            for unsafe in ("--privileged", "-v", "--mount", "print(1+2)"):
                self.assertNotIn(unsafe, self.command)
            self.assertEqual(self.input["source"], "print(1+2)")
            self.assertEqual(base64.b64decode(self.input["files"]["sample.csv"]), b"1,2")

    def test_failure_conditions(self):
        for params in ({"code": 1, "stderr": b"traceback"}, {"stdout": b""},
                       {"stdout": b"x" * 16385}, {"timeout": True}):
            result = self.simulate(**params)
            self.assertFalse(result["ok"])
            self.assertTrue(result["error"])
            self.assertTrue(result["attempted"])
            self.assertEqual(result["exit_code"], None if "timeout" in params else params.get("code", 0))

    def test_unknown_dependencies_stop_before_repair_and_do_not_expose_diagnostics(self):
        for stderr, expected in ((b'CHANGKE_MISSING:["numpy"]', "numpy"),
                                 (b'CHANGKE_MISSING:["https://private.example"]', "容器"),
                                 (b"private daemon error", "容器")):
            with self.subTest(stderr=stderr):
                result = self.simulate(code=127, stderr=stderr)
                self.assertFalse(result["ok"] or result["attempted"])
                self.assertIn(expected, result["error"])
                self.assertNotIn("private", result["error"])

    def test_cancellation_stops_an_inflight_process_and_prevents_launch(self):
        stopped = Event()
        proc = MagicMock()

        def wait(timeout):
            stopped.set()
            raise subprocess.TimeoutExpired("test", timeout)

        proc.wait.side_effect = wait
        with self.assertRaises(Cancelled):
            _wait(proc, 30, stopped)
        proc.kill.assert_called_once()
        with patch("homework_lab.subprocess.Popen") as start, self.assertRaises(Cancelled):
            run_lab("print(1)", {}, image="lab:1", cancel=stopped)
        start.assert_not_called()

    def test_outputs_in_the_project_root_are_canonical_and_still_collision_checked(self):
        project = dict(command="python", entry="src/main.py", files={"src/main.py": "print(1)"},
                       outputs=["./daily.csv", "./result.json"])
        output = self.reply(artifacts={"daily.csv": "MQo=", "result.json": "e30="})
        result = self.simulate(project=project, stdout=output)
        self.assertEqual(result["artifacts"], {"daily.csv": b"1\n", "result.json": b"{}"})
        self.assertEqual(self.input["project"]["outputs"], ["daily.csv", "result.json"])
        for outputs in (["./daily.csv", "Daily.csv"], ["./sample.csv"], ["./../file.csv"],
                        ["./.hidden.csv"], ["./sub/file.csv"], ["./src"]):
            with self.assertRaises(ValueError):
                validate_project(dict(project, outputs=outputs), {"sample.csv": b"1"})

    def test_image_option_overrides_environment_and_does_not_accept_flags(self):
        with patch.dict(os.environ, {"CHANGKE_LAB_IMAGE": "user/default:latest"}):
            self.assertFalse(lab_capabilities(image="")["enabled"])
            self.assertEqual(lab_capabilities()["image"], "user/default:latest")
            self.assertEqual(lab_capabilities(image=" dev.local:5000/team/lab:V1 ")["image"],
                             "dev.local:5000/team/lab:V1")
            for name in [None, "--privileged", "runtime:1;echo", "bad image", "lab\n--net=host"]:
                with self.assertRaises(ValueError):
                    validate_image(name)

    def test_windows_command_wrappers_and_local_copies_are_ignored(self):
        with patch("homework_lab.sys.platform", "win32"):
            for name in ("docker.exe", str(Path.cwd() / "docker.exe"), "C:/tools/docker.cmd"):
                with patch("homework_lab.shutil.which", return_value=name):
                    self.assertFalse(lab_capabilities(image="lab:1")["ready"])

    @staticmethod
    def reply(**changes):
        data = dict(stdout="3", artifacts={}, inputs={"sample.csv": sha256(b"1,2").hexdigest()})
        return json.dumps(dict(data, **changes)).encode()

    def test_multi_file_windows_linux_container_and_local_artifacts(self):
        source = {"src/main.py": "from helper import total", "src/helper.py": "total = 3"}
        project = dict(command="python", entry="src/main.py", files=source, outputs=["chart.png", "summary.csv"])
        buf = io.BytesIO()
        Image.new("RGB", (4, 3), "red").save(buf, "PNG")
        output = self.reply(artifacts={"chart.png": base64.b64encode(buf.getvalue()+b"metadata").decode(),
                                      "summary.csv": base64.b64encode(b"x,y").decode()})
        result = self.simulate(engine="docker.exe", platform="win32", stdout=output, project=project)
        self.assertTrue(result["ok"])
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["artifacts"]["summary.csv"], b"x,y")
        self.assertNotIn(b"metadata", result["artifacts"]["chart.png"])
        for arg in ("--host=npipe:////./pipe/docker_engine", "--platform=linux", "configured:v1"):
            self.assertIn(arg, self.command)
        self.assertNotIn("src/main.py", self.command)
        self.assertNotIn("student-python:v1", self.command)
        self.assertEqual(self.input["project"]["files"], source)
        self.assertEqual(self.input["hashes"], json.loads(output)["inputs"])

    def test_only_compilers_require_binary_tmpfs(self):
        for tool, entry in (("gcc", "a.c"), ("g++", "a.cpp"), ("node", "x.js")):
            project = dict(command=tool, entry=entry, files={entry:"// source"})
            reply = self.simulate("podman", project=project, stdout=self.reply())
            self.assertTrue(reply["ok"])
            self.assertEqual(any(arg.startswith("--tmpfs=/lab-bin:") for arg in self.command), tool != "node")
            self.assertIn("--read-only", self.command)

    def test_no_process_on_unsafe_project(self):
        good = dict(command="python", entry="src/main.py", files={"src/main.py":"x"})
        with patch("homework_lab.shutil.which", return_value="/usr/bin/docker"), patch("homework_lab.subprocess.Popen") as popen:
            for change in (dict(command="bash"), dict(command="node"), dict(args=["-c"]), dict(entry="../main.py"),
                           dict(outputs=["sample.csv"]), dict(outputs=["results.py"]), dict(outputs=["a.csv","A.csv"]),
                           dict(outputs=["../data.csv"]), dict(files={"src/main.py":"x"*(256*1024+1)}),
                           *(dict(files={**good["files"], name:"x"}) for name in
                             ("src/../x.py", "/a.py", "src/main.py/p.py", "SRC/MAIN.PY", "-c.py", ".startup.py"))):
                project = dict(good, **change)
                with self.assertRaises(ValueError):
                    validate_project(project, {"sample.csv":b"x"})
                self.assertFalse(run_project(project, {"sample.csv":b"x"}, image="lab")["attempted"])
            popen.assert_not_called()

    def test_result_must_match_exit_code_inputs_and_artifact_declarations(self):
        project = dict(command="node", entry="app.js", files={"app.js":"// example"}, outputs=["plot.png"])
        for raw in (self.reply(), self.reply(inputs={}), self.reply(artifacts={"plot.png":"bnVsbA=="}),
                    self.reply(exit_code=0, ok=True), b"no JSON"):
            result = self.simulate(project=project, stdout=raw)
            self.assertFalse(result["ok"])
            self.assertEqual(result["artifacts"], {})
        project["outputs"] = []
        for raw in [self.reply(inputs={}), self.reply(ok=True), self.reply(stdout="x"*16385),
                    self.reply(artifacts={"extra.txt":"dg=="})]:
            self.assertFalse(self.simulate(project=project, stdout=raw)["ok"])
        failed = self.simulate(project=project, stdout=self.reply(), code=1)
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["exit_code"], 1)
