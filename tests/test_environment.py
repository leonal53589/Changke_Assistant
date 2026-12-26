"""Environment tests never require Docker, a daemon, registry access or AI."""
from contextlib import redirect_stderr, redirect_stdout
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

import homework_environment as env
import homework_lab as lab
from homework_codex import Cancelled
import main

DOCKER = ["docker", "--host=unix:///var/run/docker.sock"]
PODMAN = ["podman", "--remote=false"]
PROJECT = dict(command="python", entry="src/main.py", files={"src/main.py": "print(1)"})
VERSIONS = {"python": "3.13.1", "node": "20.0.0", "gcc": "14.1.0", "g++": "14.1.0"}


def reply(**changes):
    data = dict(versions=VERSIONS, packages=list(env._PACKAGES), missing=[])
    return 0, json.dumps(dict(data, **changes)).encode(), b""


class Setup(unittest.TestCase):
    def setUp(self):
        self.runtime = self.mock(lab, "_runtime", return_value=DOCKER)
        self.status = self.mock(env, "_status")
        self.build = self.mock(env, "_build", return_value=True)
        self.run = self.mock(lab, "_run_container", return_value=reply())

    def mock(self, obj, name, **kwargs):
        p = patch.object(obj, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def test_missing_runtime_invalid_images_and_invalid_projects(self):
        self.runtime.return_value = []
        self.assertFalse(env.prepare("")["ready"])
        for name in ("--privileged", "foo; date", ".hidden", "name\n--network=host"):
            self.assertFalse(env.prepare(name)["ready"])
        self.assertFalse(env.diagnose("lab", project=dict(PROJECT, args="untrusted"))["ready"])
        self.status.assert_not_called()
        self.run.assert_not_called()
        self.build.assert_not_called()

    def test_detection_never_pulls_or_builds_even_if_missing(self):
        self.status.side_effect = ["linux", None]
        info = env.diagnose("")
        self.assertFalse(info["ready"] or info["built"])
        self.assertEqual(info["image"], env.DEFAULT_IMAGE)
        self.build.assert_not_called()
        self.run.assert_not_called()
        self.assertEqual([c.args[1][:2] for c in self.status.call_args_list],
                         [["version", "--format"], ["image", "inspect"]])

    def test_explicit_preparation_builds_only_the_missing_default_and_rechecks(self):
        self.runtime.return_value = PODMAN
        self.status.side_effect = ["linux", None, "", "linux", "1.7"]
        info = env.prepare("")
        self.assertTrue(info["ready"] and info["built"])
        self.assertEqual(info["runtime"], "podman")
        self.assertEqual(info["commands"], list(VERSIONS))
        self.assertEqual(info["versions"], VERSIONS)
        self.assertIn("numpy", info["packages"])
        self.build.assert_called_once_with(PODMAN, None)
        self.assertEqual(self.run.call_args.args[:3], (PODMAN, env.DEFAULT_IMAGE, env._PROBE))
        self.assertIsNone(self.run.call_args.args[3]["project"])
        self.status.side_effect = ["linux", "linux", "1.7"]
        again = env.prepare(env.DEFAULT_IMAGE)
        self.assertTrue(again["ready"])
        self.assertFalse(again["built"])
        self.assertEqual(self.build.call_count, 1)

    def test_custom_images_daemon_failure_wrong_os_and_collisions_never_build(self):
        for image, outputs in (("user:1", ["linux", None]), ("", [None]), ("", ["windows"]),
                               ("", ["linux", "windows"]), ("", ["linux", "linux", "<no value>"]),
                               ("", ["linux", None, "abc"]), ("", ["linux", None, None])):
            with self.subTest(image=image, outputs=outputs):
                self.status.side_effect = outputs
                info = env.prepare(image)
                self.assertFalse(info["ready"])
                self.assertTrue(info["error"])
        self.build.assert_not_called()
        self.run.assert_not_called()

    def test_partial_custom_environment_checks_only_the_requested_commands(self):
        self.status.return_value = "linux"
        self.run.return_value = reply(versions={"python": "3.12.1"}, packages=[])
        with patch.dict(os.environ, {"CHANGKE_LAB_IMAGE": "student:1"}):
            info = env.prepare()
        self.assertTrue(info["ready"])
        self.assertEqual(info["image"], "student:1")
        self.assertIn("node", info["missing"])
        self.assertTrue(env.diagnose("student:1", project=PROJECT)["ready"])
        cpp = dict(command="g++", entry="main.cpp", files={"main.cpp": "int main(){}"})
        info = env.diagnose("student:1", project=cpp)
        self.assertFalse(info["ready"])
        self.assertEqual(info["missing"], ["g++"])
        self.run.return_value = reply(missing=["pandas"])
        info = env.diagnose("student:1", project=PROJECT)
        self.assertFalse(info["ready"])
        self.assertIn("pandas", info["error"])
        self.build.assert_not_called()

    def test_bootstrap_probe_must_pass_and_result_is_allowlisted(self):
        self.status.side_effect = ["linux", "linux", "1.7"]
        self.run.return_value = reply(packages=[])
        self.assertFalse(env.prepare("")["ready"])
        self.status.side_effect = None
        self.status.return_value = "linux"
        for raw in ((1, b"", b"private"), (0, b"private", b""), reply(more="private"),
                    reply(versions={"python": "private"}), reply(missing=["https://private"]),
                    reply(packages=["private"]), reply(packages=None)):
            with self.subTest(raw=raw):
                self.run.return_value = raw
                info = env.diagnose("student:1")
                self.assertFalse(info["ready"])
                self.assertNotIn("private", str(info))

    def test_local_python_requires_explicit_choice_and_never_starts_docker(self):
        with patch("homework_local_lab.diagnose", return_value={"ready": True}) as smoke:
            self.assertTrue(env.diagnose("local-python", project=PROJECT)["ready"])
            smoke.assert_called_once_with(project=PROJECT, cancel=None)
            self.assertTrue(env.prepare("local-python")["ready"])
        with patch("homework_local_lab.capabilities", return_value=dict(ready=True, image="local-python")), \
                patch("homework_local_lab.execute", return_value=dict(ok=True)) as execute:
            self.assertTrue(lab.run_project(PROJECT, {}, image="local-python")["ok"])
            execute.assert_called_once_with({"project": PROJECT}, {}, cancel=None)
            self.assertFalse(lab.run_project(dict(PROJECT, args="bash"), {}, image="local-python")["ok"])
            self.assertEqual(execute.call_count, 1)
        self.runtime.assert_not_called()
        self.build.assert_not_called()

    def test_bootstrap_failure_timeout_cancel_and_no_retry(self):
        self.status.side_effect = ["linux", None, ""]
        self.build.return_value = False
        self.assertFalse(env.prepare("")["ready"])
        self.build.assert_called_once()
        self.run.assert_not_called()
        for err in [OSError("private"), subprocess.TimeoutExpired("private", 1)]:
            self.status.side_effect = err
            info = env.diagnose("student:1")
            self.assertFalse(info["ready"])
            self.assertNotIn("private", str(info))
        cancel = Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            env.prepare("", cancel=cancel)


class ProcessTests(unittest.TestCase):
    @patch("homework_environment.subprocess.Popen")
    def test_build_context_excludes_workspace_config_and_environment(self, popen):
        def fake(args, cwd, **kwargs):
            folder = Path(cwd)
            self.assertEqual([f.name for f in folder.iterdir()], ["Dockerfile"])
            self.assertEqual((folder / "Dockerfile").read_bytes(), env._DOCKERFILE.encode())
            self.assertNotIn("secret", str(kwargs["env"]))
            self.assertNotIn("DOCKER_HOST", kwargs["env"])
            self.assertNotEqual(folder, Path(kwargs["env"]["DOCKER_CONFIG"]))
            self.assertNotIn("shell", kwargs)
            self.assertEqual(args[-3:], ["--tag", env.DEFAULT_IMAGE, "."])
            proc = MagicMock()
            proc.__enter__.return_value.wait.return_value = 0
            return proc

        popen.side_effect = fake
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://remote", "CHANGKE_AI_KEY": "secret"}):
            for runtime in (DOCKER, PODMAN):
                self.assertTrue(env._build(runtime, None))
                self.assertFalse(Path(popen.call_args.kwargs["cwd"]).exists())
        self.assertIn("--http-proxy=false", popen.call_args.args[0])

    @patch("homework_environment.subprocess.Popen")
    def test_runtime_queries_discard_stderr_and_truncate(self, popen):
        proc = popen.return_value.__enter__.return_value
        proc.wait.return_value = 0
        for data, expected in ((b"linux\n", "linux"), (b"x" * 513, None)):
            proc.stdout = io.BytesIO(data)
            proc.stderr = io.BytesIO(b"private")
            self.assertEqual(env._status(PODMAN, ["info"], None), expected)
        proc.kill.assert_called()

    def test_python_scan_sees_local_helpers_ignores_optional_imports_never_runs_code(self):
        files = {"src/main.py": ("from helper import f\ntry:\n import fixture_optional\nexcept ImportError:\n"
                                 " pass\nopen('should_not_run','w').close()"),
                 "src/helper.py": "import fixture_missing_external as x\nimport os, sys\n"}
        with tempfile.TemporaryDirectory() as tmp:
            # Run only the constant diagnostic script. Empty PATH omits tool checks.
            proc = subprocess.run([sys.executable, "-I", "-B", "-c", env._PROBE], cwd=tmp,
                                  env={**os.environ, "PATH": tmp},
                                  input=json.dumps(dict(project=dict(PROJECT, files=files), packages=[])).encode(),
                                  capture_output=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            versions, _, missing = env._results(proc.stdout)
            self.assertIn("python", versions)
            self.assertEqual(missing, ["fixture_missing_external"])
            self.assertFalse((Path(tmp) / "should_not_run").exists())

    def test_python_missing_module_exits_before_either_execution_protocol(self):
        source = "open('should_not_run','w').close()\nimport fixture_missing_external\n"
        for key, script, body in (("source", lab._BOOTSTRAP, source),
                                  ("project", lab._PROJECT, dict(PROJECT, files={"src/main.py": source}))):
            with tempfile.TemporaryDirectory() as tmp:
                proc = subprocess.run([sys.executable, "-I", "-B", "-c", script], cwd=tmp,
                                      input=json.dumps({key: body, "files": {}, "hashes": {}}).encode(),
                                      capture_output=True, timeout=10)
                self.assertEqual(proc.returncode, 127, proc.stderr)
                self.assertIn("fixture_missing_external", lab._missing_error(proc.stderr))
                self.assertFalse((Path(tmp) / "experiment").exists())


class LabCliTests(unittest.TestCase):
    def invoke(self, *args, code=0):
        out = io.StringIO()
        err = io.StringIO()
        with patch.object(sys, "argv", ["main.py", *args]), redirect_stdout(out), redirect_stderr(err), \
                patch.object(main, "get_authenticated_session") as login, patch.object(main, "_directory") as directory:
            if code:
                with self.assertRaises(SystemExit) as exc:
                    main.main()
                self.assertEqual(exc.exception.code, code)
            else:
                main.main()
            login.assert_not_called()
            directory.assert_not_called()
        if "--json" in args:
            self.assertEqual(err.getvalue(), "")
            self.assertEqual(len(out.getvalue().splitlines()), 1)
            return json.loads(out.getvalue())
        return out.getvalue()

    @patch("homework_environment.prepare")
    @patch("homework_environment.diagnose")
    def test_local_only_explicit_prepare_check_and_failure(self, inspect, prepare):
        ready = dict(ready=True, image="student:1", runtime="docker", commands=["python"],
                     versions={"python":"3.12.1"}, packages=["numpy"], message="ok", error="", built=False)
        inspect.return_value = prepare.return_value = ready
        data = self.invoke("--check-lab", "--lab-image", "student:1", "--json")
        self.assertEqual(data, dict(ok=True, action="check-lab", lab=ready))
        inspect.assert_called_once_with(image="student:1")
        prepare.assert_not_called()
        self.assertIn("3.12.1", self.invoke("--check-lab"))
        self.assertEqual(self.invoke("--prepare-lab", "--json")["action"], "prepare-lab")
        prepare.assert_called_once_with(image=None)
        inspect.return_value = dict(ready, ready=False, error="missing", message="missing")
        self.assertIn("missing", self.invoke("--check-lab", "--lab-image", "local-python", code=1))
        self.assertEqual(self.invoke("--check-lab", "--json", code=1)["error"], "lab_unavailable")

    @patch("homework_environment.prepare")
    @patch("homework_environment.diagnose")
    def test_conflicts_fail_before_starting_any_operation(self, inspect, prepare):
        for option in (["--prepare"], ["--todos"], ["--generate", "12-34"], ["--status"], ["--usage"],
                       ["--account", "7"], ["--dir", "."], ["--input-price", "0"], ["--output-price", "1"],
                       ["--clear-price"], ["--all"], ["--course-ids", "1"], ["--engine", "gemini"],
                       ["--model", "abc"], ["--relogin"], ["--test-engine"], ["--check-lab"],
                       ["--lab-image", "bad image"]):
            with self.subTest(option=option):
                error = self.invoke("--prepare-lab", *option, "--json", code=2)
                self.assertEqual(error["error"], "invalid_arguments")
        self.invoke("--lab-image", "student:1", "--todos", "--json", code=2)
        inspect.assert_not_called()
        prepare.assert_not_called()

    def test_check_lab_does_not_initialize_a_user_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "unused"
            variables = dict(os.environ, CHANGKE_DATA_DIR=str(profile), CHANGKE_DOWNLOAD_DIR=str(profile),
                             CHANGKE_LAB_IMAGE="", PATH=tmp)
            proc = subprocess.run([sys.executable, "-B", str(Path(main.__file__).resolve()), "--check-lab", "--json"],
                                  cwd=tmp, capture_output=True, env=variables, timeout=15)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(json.loads(proc.stdout)["error"], "lab_unavailable")
            self.assertFalse(profile.exists())


class DesktopLabTests(unittest.TestCase):
    def setUp(self):
        from homework_service import HomeworkService
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for target, result in (("homework_codex.detect", (False, "offline")),
                               ("homework_gemini.detect", (False, "offline")),
                               ("homework_antigravity.detect", (False, "offline"))):
            mock = patch("homework_service." + target, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)
        self.lms = MagicMock()
        self.lms.account.return_value = 13
        with patch("homework_service.HomeworkLMS", return_value=self.lms), \
                patch.dict(os.environ, CHANGKE_LAB_IMAGE=""):
            self.service = HomeworkService(None, 13, directory=Path(folder.name).resolve())
        self.addCleanup(self.service.close)
        self.settings = json.dumps(dict(image="", repairs=2))
        self.success = dict(ready=True, image=env.DEFAULT_IMAGE, commands=["python"], runtime="docker",
                            versions={"python":"3.13.1"}, packages=[], missing=[], error="", message="ok", built=True)

    def idle(self):
        worker = self.service._worker
        if worker is not None:
            worker.join(timeout=5)
        state = self.service.state()
        self.assertFalse(state["busy"] or state["lab"]["checking"])
        self.lms.todos.assert_not_called()
        self.lms.submissions.assert_not_called()
        return state

    def test_enable_only_after_verified_preparation(self):
        flow = self.service.workflow
        before = flow.read()
        with patch.object(env, "diagnose", return_value=self.success):
            self.assertTrue(self.service.action("lab_check", feedback=self.settings)["success"])
            self.assertEqual(self.idle()["lab"]["diagnostics"], self.success)
            self.assertEqual(flow.read(), before)
        failure = dict(self.success, ready=False, error="missing", message="missing")
        with patch.object(env, "prepare", side_effect=[failure, self.success]) as build:
            for invalid in (dict(image="untrusted:1", repairs=0), dict(image="", repairs=3)):
                self.assertFalse(self.service.action("lab_prepare", feedback=json.dumps(invalid))["success"])
            build.assert_not_called()
            self.assertTrue(self.service.action("lab_prepare", feedback=self.settings)["success"])
            self.assertFalse(self.idle()["lab"]["diagnostics"]["ready"])
            self.assertEqual(flow.read(), before)
            self.assertTrue(self.service.action("lab_prepare", feedback=self.settings)["success"])
            info = self.idle()
            self.assertFalse(info["error"])
            self.assertEqual(flow.read()["lab_image"], env.DEFAULT_IMAGE)
            self.assertEqual(flow.read()["repairs"], 2)

    def test_cancellation_never_applies_a_late_result(self):
        before = self.service.workflow.read()
        started = Event()

        def late(image, cancel):
            started.set()
            self.assertTrue(cancel.wait(5))
            return self.success

        with patch.object(env, "prepare", side_effect=late):
            self.assertTrue(self.service.action("lab_prepare", feedback=self.settings)["success"])
            self.assertTrue(started.wait(5))
            self.assertTrue(self.service.state()["lab"]["checking"])
            self.assertTrue(self.service.action("cancel")["success"])
            self.assertIsNone(self.idle()["lab"]["diagnostics"])
            self.assertEqual(self.service.workflow.read(), before)
