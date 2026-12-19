"""Container invocation is always mocked, including on machines with Docker."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from homework_lab import lab_inputs, run_lab


class TestLab(unittest.TestCase):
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

    def simulate(self, engine="docker", code=0, stdout=b"3", stderr=b"", timeout=False):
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
              patch("homework_lab.sys.platform", "linux"),
              patch("homework_lab.shutil.which", side_effect=lambda e: f"/usr/bin/{e}" if e == engine else None),
              patch("homework_lab.subprocess.run") as cleanup,
              patch("homework_lab.subprocess.Popen", side_effect=start)):
            result = run_lab("print(1+2)", {"sample.csv": b"1,2"})
            if timeout or len(stdout) > 16384:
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
