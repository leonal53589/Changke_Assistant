"""Local numeric oracles, intentional model mistakes and bounded rework. No real accounts."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import homework_ai
from homework_codex import Cancelled
import homework_engines
from homework_jobs import Store
import homework_steps
import homework_verify as verifier
import main


MARK = "CHANGKE_METRICS "
CONSTANT = """print('CHANGKE_METRICS {"mean":5}')"""
GOOD = """import csv, json
with open("samples.csv", encoding="utf-8") as f:
    values = [float(row["value"]) for row in csv.DictReader(f)]
print("CHANGKE_METRICS", json.dumps(dict(mean=sum(values)/len(values))))
"""
DATA = b"value\n2\n8\n"
TASK = "请编写 Python 程序读取 samples.csv，求平均值，交付源码和报告。"


def program(source):
    return dict(project=dict(command="python", entry="main.py", files={"main.py":source}))


def result(value):
    return dict(attempted=True, ok=True, exit_code=0, stdout=MARK + json.dumps({"mean":value}),
                error="", artifacts={})


def delivery(value=5, *, include=True):
    files = [dict(name="报告.txt", content=f"平均值={value}")]
    if include:
        files.append(dict(name="main.py", source="main.py"))
    return dict(complete=True, files=files, checks=[], zip="结果.zip" if include else "")


def fake_run(project, data, **kwargs):
    numbers = [float(n) for n in data["samples.csv"].splitlines()[1:]]
    return result(sum(numbers)/len(numbers) if project["files"]["main.py"] == GOOD else 5)


class Rules(unittest.TestCase):
    def test_strict_inference_and_json_or_tsv_inputs(self):
        for filename, data in [("s.json", b"[3.5, 1, 3, 2]"), ("x.tsv", b"x\tname\n3.5\ta\n1\tb\n3\tc\n2\td")]:
            rule = verifier.infer({"title":"Python minimum, max, median, count, mean, sum, range"},
                                  {filename:data})
            self.assertEqual(set(rule["metrics"]), {"min","max","mean","median","count","range","sum"})
            expected = dict(min=1, max=3.5, count=4, mean=2.375, median=2.5, range=2.5, sum=9.5)
            self.assertFalse(verifier.compare(rule, data, dict(stdout=MARK + json.dumps(expected))))
            self.assertEqual(len(set(raw for _, raw in verifier.cases(rule, data))), 3)
        for desc, data in [("Python 加权平均值", DATA), ("Python administer domain", DATA),
                           ("Python 求和", b"value\nab"), (TASK, b"X,x\n1,2"), (TASK,b"x,y\n1,2")]:
            self.assertIsNone(verifier.infer({"title":desc}, {"x.csv":data}))
        self.assertIsNone(verifier.infer({"title":TASK}, {"x.csv":DATA, "y.csv":DATA}))
        self.assertIsNone(verifier.infer({"title":TASK}, {"x.json":b"[true, 1]"}))

    def test_meter_precedence_fee_and_perturbed_artifact(self):
        task = {"title":"Python 实验按日电量删除空和负值，最后有效记录。daily.csv 峰值，有效行数，0.62元电费"}
        header = b"date,station,kwh\n"
        raw = header + b"2026-01-01,A,8.26\n2026-01-01,B,3\n2026-01-01,B,0.01\n2026-01-01,A,-4\n"
        rule = verifier.infer(task, {"meter.csv":raw})
        self.assertIsNone(verifier.infer(task, {"meter.csv":raw.replace(b"2026-01-01", b"fake@example.com")}))
        self.assertIsNone(verifier.infer(task, {"meter.csv":raw.replace(b"2026-01-01", b"2026-02-31")}))
        answer = dict(stdout=MARK + '{"sum":8.27,"peak_date":"2026-01-01","count":2,"fee":5.13}',
                      artifacts={"daily.csv":b"date,kwh\n2026-01-01,8.27\n"})
        self.assertFalse(verifier.compare(rule, raw, answer))
        answer["artifacts"]["daily.csv"] = b"date,kwh\n2026-01-01,8.3\n"
        self.assertIn("每日结果", verifier.compare(rule, raw, answer))

    def test_untrusted_output_and_hidden_error_never_persist(self):
        rule = verifier.infer({"title":TASK}, {"samples.csv":DATA})
        def fail(_):
            return dict(attempted=True, exit_code=1, ok=False, error="sensitive text and fake@example.com")
        trials = verifier.assess(rule, {"samples.csv":DATA}, result(5), fail, lambda: None)
        self.assertEqual([t["passed"] for t in trials], [True, False, False])
        self.assertNotIn("sensitive", json.dumps(trials))
        raw = "noise" * 4000 + "\n" + MARK + '{"mean":5,"secret":"never-print"}'
        output = verifier.excerpt(raw)
        self.assertTrue(output.startswith(MARK))
        self.assertNotIn("never-print", output)
        self.assertTrue(verifier.review(delivery(6)["files"], output, {}))
        self.assertTrue(verifier.review(delivery(5)["files"], "noise", {}, required=["mean"]))
        self.assertEqual(verifier.report_check(delivery(5)["files"], "noise", []), "unmatched")

    def test_match_all_labels_fill_and_artifact_bytes(self):
        for text in ("均值 3", "平均值：3", "mean=3.2", "平均值=5\n平均值=4", "| 平均值 | 7 |"):
            files = [dict(name="报告.docx", fill={"p1":text})]
            self.assertTrue(verifier.review(files, "均值=5", {}), text)
        self.assertFalse(verifier.review(delivery(5)["files"], "mean=5.0001", {}, required=["mean"]))
        self.assertTrue(verifier.review([dict(name="data/a.csv",content="faked")], "", {"a.csv":b"real"}))
        experiment = program("print(1)")
        for name, body in [("renamed.js",b"print(1)"),("main.py",b" print(1)")]:
            self.assertFalse(homework_steps.check_sources({name:body}, experiment))
        self.assertTrue(homework_steps.check_sources({"test.py":b"print(1)\r\n"}, experiment))

    def test_summary_only_has_counts_not_private_details(self):
        row = dict(kind="experiment", report_check="failed", trials=[dict(passed=True, detail="private")])
        data = main._summary("1-2", {}, dict(runs=[row]))
        self.assertEqual(data["verification"], dict(report="failed",passed=1,total=1))
        self.assertNotIn("private", json.dumps(data))
        row.update(report_check="private")
        self.assertIsNone(main._summary("1-2", {}, dict(runs=[row]))["verification"]["report"])


class Repair(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        src = self.root / "samples.csv"
        src.write_bytes(DATA)
        self.args = dict(description=TASK, title="统计实验", course="合成数据", context="", materials=[src],
                         image="local-python", repairs=2)
        self.prompts = []

    def generate(self, *steps, provider="api", **overrides):
        prompts = self.prompts = []
        responses = iter(steps)
        def answer(**args):
            prompts.append(json.loads(json.dumps(args["task"])))
            value = next(responses)
            if isinstance(value, BaseException):
                raise value
            return json.dumps(value)
        out = self.root / str(len(list(self.root.iterdir())))
        out.mkdir()
        args = dict(self.args, output=out, **overrides)
        if provider == "api":
            return homework_ai.generate(**args, ask=answer)
        model = homework_engines.catalog(provider)[0][0]["id"]
        with patch("homework_"+provider+".ask", side_effect=answer) as mock:
            generated = homework_engines.generate(**args, engine=provider, model=model, effort="high")
            self.assertTrue(all(call.kwargs["model"] == model for call in mock.call_args_list))
            return generated

    def closed_loop(self, provider):
        data = self.generate(program(CONSTANT), program(GOOD), delivery(6), delivery(5,include=False), provider=provider)
        self.assertTrue(data["complete"], data["checks"])
        self.assertEqual(len(self.prompts), 4)
        first, last = data["runs"]
        self.assertFalse(first["verified"])
        self.assertEqual(first["exit_code"], 0)
        self.assertTrue(first["trials"][0]["passed"])
        self.assertIn("小数精度", self.prompts[1]["experiment"]["error"])
        self.assertIn("mean", self.prompts[3]["report_issues"][0])
        self.assertEqual(last["report_check"], "passed")
        self.assertTrue(all(t["passed"] for t in last["trials"]))
        with ZipFile(data["files"][0]) as z:
            self.assertEqual(z.read("main.py").decode(), GOOD)
            self.assertEqual(z.read("报告.txt").decode(), "平均值=5")

    def test_all_structured_adapters_repair_with_the_selected_engine(self):
        for engine in ("deepseek","antigravity","gemini","api"):
            with self.subTest(engine=engine), patch("homework_ai.run_project",side_effect=fake_run) as runs:
                self.closed_loop(engine)
                self.assertEqual(runs.call_count, 6)

    @unittest.skipUnless(os.getenv("CHANGKE_TEST_LOCAL_PYTHON") == "1", "需显式启用 Linux 隔离实测")
    def test_bubblewrap_repairs_using_real_exit_zero_and_csv_replay(self):
        self.closed_loop("api")

    @patch("homework_ai.run_project",side_effect=fake_run)
    def test_repair_budget_is_shared_and_cannot_upgrade_failure(self, run):
        data = self.generate(program(CONSTANT),program(GOOD),delivery(99),repairs=1)
        self.assertFalse(data["complete"])
        self.assertEqual(data["runs"][-1]["report_check"], "failed")
        self.assertEqual(run.call_count, 6)
        self.assertTrue(any("实测值" in s for s in data["checks"]))
        data = self.generate(program(CONSTANT), delivery(),repairs=0)
        self.assertFalse(data["complete"])
        self.assertFalse(data["runs"][-1]["verified"])
        self.assertEqual(run.call_count, 9)
        self.assertFalse(self.generate(delivery(5,include=False),repairs=0)["complete"])

    @patch("homework_ai.run_project",side_effect=fake_run)
    def test_resume_after_report_repair_reuses_experiment_and_corrected_draft(self, run):
        job = Store(self.root).enqueue({"id":"1-2", "version":"1"}, {"label":"mock"}, group="test")
        job.start()
        with patch("homework_ai._render", side_effect=OSError), self.assertRaises(OSError):
            self.generate(program(GOOD),delivery(6),delivery(),job=job)
        self.assertEqual(job.row["report_repairs"], 1)
        self.assertEqual(len(self.prompts), 3)
        self.assertTrue(self.generate(job=job)["complete"])
        self.assertFalse(self.prompts)
        self.assertEqual(run.call_count, 3)

    @patch("homework_ai.run_project",side_effect=fake_run)
    def test_changed_code_can_be_repaired_without_rerun(self, run):
        bad = delivery()
        bad["files"][1] = dict(name="main.py",content=" print(5)")
        self.assertTrue(self.generate(program(GOOD),bad,delivery())["complete"])
        self.assertIn("交付源码", self.prompts[2]["report_issues"][0])
        self.assertEqual(run.call_count, 3)

    @patch("homework_ai.run_project",side_effect=fake_run)
    def test_missing_source_repaired_with_bounded_guide_criteria(self, run):
        answer = self.generate(delivery(5,include=False),program(GOOD),delivery(), repairs=1,
                               description="见附件", verification_guide=TASK)
        self.assertTrue(answer["complete"])
        self.assertIn("project_needed", self.prompts[1])
        self.assertNotIn("requirements_text",self.prompts[0])
        self.assertEqual(run.call_count,3)

    @patch("homework_ai.run_project",side_effect=fake_run)
    def test_interrupted_report_request_already_used_its_slot(self, run):
        job = Store(self.root).enqueue({"id":"1-2", "version":"1"}, {"label":"mock"}, group="test")
        job.start()
        with self.assertRaises(Cancelled):
            self.generate(program(GOOD),delivery(6),Cancelled(),job=job,repairs=1)
        self.assertEqual(job.row["repair_attempts"],1)
        self.assertFalse(self.generate(job=job,repairs=1)["complete"])
        self.assertFalse(self.prompts)
        self.assertEqual(run.call_count,3)

    def test_cancellation_stops_before_first_hidden_case(self):
        stop = Event()
        def cancel(*args, **kwargs):
            stop.set()
            return result(5)
        with patch("homework_ai.run_project",side_effect=cancel) as run, self.assertRaises(Cancelled):
            self.generate(program(GOOD),cancel=stop)
        self.assertEqual(len(self.prompts), 1)
        run.assert_called_once()
