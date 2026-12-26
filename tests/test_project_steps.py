"""Offline AI workflow tests. Model responses and all execution are local fixtures."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from docx import Document
from PIL import Image

from homework_ai import generate
from homework_codex import Cancelled
from homework_jobs import Store


def project(mark):
    return dict(project=dict(command="python", entry="src/main.py", outputs=["plot.png", "summary.csv"],
                             files={"src/main.py": "from helper import value\nprint(value)",
                                    "src/helper.py": f"value = {mark}"}))


def delivery(*files, package=""):
    return dict(complete=True, checks=["核对测量值"], files=list(files), zip=package)


def execution(code):
    if code == 0:
        chart = io.BytesIO()
        Image.new("RGB", (8, 6), "blue").save(chart, format="PNG")
        return dict(ok=True, attempted=True, exit_code=0, stdout="3.14", error="",
                    artifacts={"plot.png": chart.getvalue(), "summary.csv": b"value\n3.14"})
    return dict(ok=False, attempted=code is not None, exit_code=code, stdout="", error="missing column",
                artifacts={})


@patch("homework_ai.run_project")
class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        source = self.root / "data.csv"
        source.write_bytes(b"value\n3.14")
        self.out = self.root / "result"
        self.out.mkdir()
        self.args = dict(title="计算值", course="测试", description="生成报告", materials=[source], context="",
                         output=self.out, image="python:3.12-slim", repairs=1)

    def generate(self, *replies, **options):
        records = iter(replies)
        self.tasks = []

        def ask(*, system, task):
            self.tasks.append(json.loads(json.dumps(task)))
            return json.dumps(next(records))

        return generate(**dict(self.args, ask=ask, **options))

    def test_repaired_project_packages_verified_sources_and_actual_chart(self, run):
        previous, repaired = project("bad"), project("3.14")
        failure, success = execution(1), execution(0)
        run.side_effect = [failure, success]
        files = [{"name": name, "source": name} for name in repaired["project"]["files"]]
        files.extend([{"name": "报告.docx", "content": "# 分析\n![图 1 测量值](plot.png)\n图 1 显示测量值为 3.14。"},
                      {"name": "results/figure.png", "source": "plot.png"},
                      {"name": "results/values.csv", "source": "summary.csv"}])
        result = self.generate(previous, repaired, delivery(*files, package="工程.zip"))
        self.assertTrue(result["complete"], result["checks"])
        self.assertEqual([r["exit_code"] for r in result["runs"]], [1, 0])
        self.assertEqual([r["verified"] for r in result["runs"]], [False, True])
        self.assertEqual(len(self.tasks), 3)
        self.assertEqual(self.tasks[0]["lab_inputs"], ["data.csv"])
        self.assertEqual(self.tasks[1]["experiment"]["error"], failure["error"])
        self.assertEqual(self.tasks[2]["experiment"]["stdout"], "3.14")
        self.assertEqual(self.tasks[2]["experiment"]["artifacts"], ["plot.png", "summary.csv"])
        for call, item in zip(run.call_args_list, (previous, repaired)):
            self.assertEqual(call.args, (item["project"], {"data.csv": b"value\n3.14"}))
            self.assertEqual(call.kwargs, {"image": "python:3.12-slim"})
        with ZipFile(result["files"][0]) as z:
            self.assertEqual(z.namelist(), [entry["name"] for entry in files])
            self.assertEqual(z.read("src/helper.py"), b"value = 3.14")
            self.assertEqual(z.read("results/figure.png"), success["artifacts"]["plot.png"])
            self.assertEqual(z.read("results/values.csv"), success["artifacts"]["summary.csv"])
            report = Document(io.BytesIO(z.read("报告.docx")))
            self.assertEqual(len(report.inline_shapes), 1)

    def test_repair_budget_exhausted_stays_incomplete(self, run):
        run.return_value = execution(1)
        result = self.generate(project("bad"), project("bad_again"), delivery({"name":"部分.txt", "content":"缺列"}))
        self.assertEqual(run.call_count, 2)
        self.assertFalse(result["complete"])
        self.assertEqual(len(result["runs"]), 2)
        self.assertFalse(any(r["verified"] for r in result["runs"]))

    def _verified_zip(self, run):
        run.return_value = execution(0)
        job = Store(self.root).enqueue({"id":"1-2", "version":"1"}, {"label":"mock"}, group="test")
        job.start()
        code = project("3.14")
        files = [{"name":"src/main.py", "source":"src/main.py"},
                 {"name":"src/helper.py", "content":code["project"]["files"]["src/helper.py"]},
                 {"name":"results/图.png", "source":"plot.png"},
                 {"name":"results/数据.csv", "source":"summary.csv"},
                 {"name":"report.txt", "content":"旧稿"}]
        result = self.generate(code, delivery(*files, package="项目.zip"), job=job)
        self.assertTrue(result["complete"])
        job.update(status="done")
        reopened = Store(self.root).open({"id":"1-2", "version":"1"}, reuse=True)
        reopened.start(reuse=True, options={})
        self.assertNotIn("旧稿", str(reopened.read("retained")))
        self.args["output"] = self.root / "revision"
        self.args["output"].mkdir()
        return reopened, result["files"][0]

    def test_report_reuse_retains_verified_project_and_artifacts(self, run):
        job, original = self._verified_zip(run)
        reply = delivery({"name":"report.txt", "content":"更新后"}, package="另一个名称.zip")
        result = self.generate(reply, job=job)
        self.assertTrue(result["complete"])
        self.assertEqual(len(self.tasks), 1)
        self.assertEqual(result["files"][0].name, original.name)
        with ZipFile(original) as old, ZipFile(result["files"][0]) as new:
            self.assertEqual(old.namelist(), new.namelist())
            for path in old.namelist():
                if path != "report.txt":
                    self.assertEqual(old.read(path), new.read(path))
            self.assertEqual(new.read("report.txt").decode(), "更新后")
        run.assert_called_once()

    def test_report_reuse_rejects_replacements_and_missing_report(self, run):
        job, _ = self._verified_zip(run)
        for changed in ({"name":"src/main.py", "content":"print('modified')"},
                        {"name":"results/数据.csv", "content":"changed"}):
            job.update(draft="")
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "不能替换"):
                self.generate(delivery(changed, {"name":"report.txt", "content":"新稿"}), job=job)
        job.update(draft="")
        with self.assertRaisesRegex(ValueError, "未收到新的报告"):
            self.generate(delivery({"name":"src/main.py", "source":"src/main.py"}), job=job)
        self.assertFalse(list(self.args["output"].iterdir()))
        run.assert_called_once()

    def test_third_request_cannot_escape_repair_limit(self, run):
        run.return_value = execution(1)
        with self.assertRaises(ValueError):
            self.generate(project("bad"), project("bad_again"), project("bad_third"))
        self.assertEqual(run.call_count, 2)
        self.assertFalse(list(self.out.iterdir()))

    def test_missing_environment_no_repeat(self, run):
        run.return_value = execution(None)
        result = self.generate(project("3"), delivery({"name":"草稿.txt", "content":"缺环境"}))
        self.assertFalse(result["complete"])
        run.assert_called_once()

    def test_disabled_or_invalid_request_never_executes(self, run):
        malformed = project("3")
        malformed["project"]["command"] = "shell"
        mixed = dict(delivery(), **project("3"))
        for request, image in ((project("3"), ""), (malformed, "lab:1"), (mixed, ""), (mixed, "lab:1")):
            with self.assertRaises(ValueError):
                self.generate(request, image=image)
        run.assert_not_called()

    def test_cancel_before_start_and_after_failed_run(self, run):
        cancel = Event()
        cancel.set()
        with self.assertRaises(Cancelled):
            self.generate(cancel=cancel)
        run.assert_not_called()
        cancel.clear()

        def failed(*args, **kwargs):
            cancel.set()
            return execution(1)

        run.side_effect = failed
        with self.assertRaises(Cancelled):
            self.generate(project("bad"), cancel=cancel)
        self.assertEqual(len(self.tasks), 1)
        self.assertFalse(list(self.out.iterdir()))

    def test_unknown_artifact_cannot_be_substituted(self, run):
        run.return_value = execution(0)
        with self.assertRaises(ValueError):
            self.generate(project("3.14"), delivery({"name":"report.png", "source":"not_in_result.png"}))
        self.assertFalse(list(self.out.iterdir()))

    def test_missing_data_stops_before_model_or_run(self, run):
        ask = Mock()
        self.args["materials"][0].write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "data.csv"):
            generate(**self.args, ask=ask)
        ask.assert_not_called()
        run.assert_not_called()
