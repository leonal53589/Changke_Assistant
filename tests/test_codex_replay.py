"""Persisted Codex responses and local verification. No CLI, container or network."""
import csv
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import homework_codex as codex
from homework_evidence import run_record
from homework_jobs import Store


def result(*, stdout="平均值=5", ok=True, attempted=True):
    return dict(stdout=stdout, error="" if ok else "runtime error", attempted=attempted,
                exit_code=(0 if ok else 1) if attempted else None, ok=ok, artifacts={})


def delivery(report="平均值=5", *, programs=("main.py",), body="print(5)", check=True):
    def provide(work, schema, prompt, progress, cancel, model, effort):
        files = []
        for name in programs:
            (work / "result" / name).write_text(body, encoding="utf-8")
            files.append(dict(name=name, source=name, format="text"))
        if report is not None:
            (work / "result/answer.md").write_text(report, encoding="utf-8")
            files.append(dict(name="answer.docx", source="answer.md", format="report"))
        runs = [] if check is None else [run_record("codex", "check", "python", "平均值=5", int(not check))]
        return dict(complete=check is not False, files=files, checks=[], zip="", runs=runs)
    return provide


class Replay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.table = self.root / "sample.csv"
        self.table.write_bytes(b"value\n2\n8\n")
        self.task = dict(id="1-2", version="a")
        self.store = Store(self.root)
        self.job = self.store.enqueue(self.task, {"label": "test"}, group="cli")
        self.job.start()
        self.replies = []

        def invoke(*args):
            self.assertTrue(self.replies, "unexpected extra model call")
            return self.replies.pop(0)(*args)

        cli = patch("homework_codex._run", side_effect=invoke)
        lab = patch("homework_lab.run_project", return_value=result())
        self.addCleanup(cli.stop)
        self.addCleanup(lab.stop)
        self.cli = cli.start()
        self.lab = lab.start()
        self.output = 0

    def generate(self, *, repairs=1, image="student:1", data=False):
        self.output += 1
        folder = self.root / f"work{self.output}"
        folder.mkdir()
        return codex.generate(title="统计实验", course="合成", description="用程序计算平均值", context="",
                              materials=[self.table] if data else [], output=folder,
                              image=image, repairs=repairs, job=self.job)

    def restart(self, *, reuse=False):
        self.store.pause(interrupted=True)
        self.job = Store(self.root).open(self.task, reuse=reuse)
        self.job.start(reuse=reuse)

    def test_cancel_during_replay_resumes_the_existing_sources(self):
        self.replies = [delivery()]
        self.lab.side_effect = [codex.Cancelled(), result()]
        with self.assertRaises(codex.Cancelled):
            self.generate()
        self.assertFalse(self.job.row["verified"])
        self.assertTrue(self.job.read("experiment")["pending"])
        self.restart()
        answer = self.generate()
        self.assertTrue(answer["complete"])
        self.assertEqual(answer["runs"][-1]["report_check"], "passed")
        self.assertEqual((self.cli.call_count, self.lab.call_count), (1, 2))
        self.assertEqual(self.lab.call_args.args[0]["files"], {"main.py": "print(5)"})
        self.assertNotIn("print(5)", self.store.index.read_text(encoding="utf-8"))

    def test_unavailable_does_not_spend_or_bypass_repair_allowance(self):
        self.replies = [delivery(body="print(4)"), delivery()]
        self.lab.side_effect = [result(ok=False, attempted=False), result(ok=False), result()]
        first = self.generate()
        self.assertFalse(first["complete"])
        self.assertEqual(first["runs"][-1]["kind"], "unavailable")
        self.assertFalse(self.job.row["verified"])
        self.assertEqual(self.cli.call_count, 1)
        self.restart()
        self.assertTrue(self.generate()["complete"])
        self.assertEqual((self.cli.call_count, self.lab.call_count), (2, 3))
        self.assertEqual(self.job.read("experiment")["count"], 2)
        self.assertIn("runtime error", self.cli.call_args.args[2])

    def test_repaired_code_uses_hidden_inputs_and_report_revision_only_reuses_result(self):
        self.replies = [delivery(body="constant"), delivery("平均值=9", body="general"),
                        delivery(programs=(), check=None)]

        def execute(project, inputs, **kwargs):
            col = [float(row["value"]) for row in csv.DictReader(io.StringIO(inputs["sample.csv"].decode()))]
            mean = 5 if project["files"]["main.py"] == "constant" else sum(col) / len(col)
            return result(stdout='CHANGKE_METRICS {"mean":%s}' % mean)

        self.lab.side_effect = execute
        answer = self.generate(repairs=2, data=True)
        self.assertTrue(answer["complete"], answer["checks"])
        self.assertEqual((self.cli.call_count, self.lab.call_count), (3, 6))
        rows = [r for r in answer["runs"] if r["kind"] == "experiment"]
        self.assertEqual([r["verified"] for r in rows], [False, True])
        self.assertEqual(rows[-1]["report_check"], "passed")
        self.assertNotIn("report_error", rows[-1])
        self.assertIn("严禁重新执行", self.cli.call_args.args[2])
        self.assertIn("不符", self.cli.call_args.args[2])
        self.assertEqual(answer["files"][0].read_bytes(), b"general")
        self.assertEqual(self.job.row["codex_repairs"], 2)

    def test_shared_repair_budget_survives_resume_and_reuse_starts_fresh(self):
        self.replies = [delivery(body="bad"), delivery("平均值=9")]
        self.lab.side_effect = [result(ok=False), result()]
        for _ in range(2):
            answer = self.generate()
            self.assertFalse(answer["complete"])
            self.assertEqual(answer["runs"][-1]["report_check"], "failed")
            self.assertTrue(self.job.row["verified"])
            self.restart()
        self.assertEqual((self.cli.call_count, self.lab.call_count), (2, 2))
        self.restart(reuse=True)
        self.replies = [delivery("平均值=99", programs=(), check=None), delivery(programs=(), check=None)]
        revised = self.generate()
        self.assertTrue(revised["complete"])
        self.assertEqual(self.job.row["codex_repairs"], 1)
        self.assertEqual((self.cli.call_count, self.lab.call_count), (4, 2))
        self.assertEqual(revised["runs"][-1]["report_check"], "passed")

    def test_dropped_program_and_ambiguous_entry_never_inherit_agent_success(self):
        self.replies = [delivery(programs=("a.py", "b.py")), delivery(programs=())]
        answer = self.generate(data=True)
        self.assertFalse(answer["complete"])
        self.assertFalse(self.job.row["verified"])
        self.assertIn("源码", answer["runs"][-1]["output"])
        self.assertIn("入口", self.cli.call_args.args[2])
        self.lab.assert_not_called()
        self.restart()
        self.assertFalse(self.generate(data=True)["complete"])
        self.assertEqual(self.cli.call_count, 2)

    def test_last_turn_without_a_check_cannot_keep_using_an_old_failed_check(self):
        self.replies = [delivery(programs=(), check=False), delivery(programs=(), check=None)]
        answer = self.generate(image="", repairs=2)
        self.assertTrue(answer["complete"])
        self.assertFalse(self.job.row["verified"])
        self.restart()
        self.generate(image="", repairs=2)
        self.assertEqual(self.cli.call_count, 2)

    def test_failed_automatic_call_is_counted_before_dispatch(self):
        def stop(*args):
            raise codex.Cancelled()
        self.replies = [delivery(), stop]
        self.lab.return_value = result(ok=False)
        with self.assertRaises(codex.Cancelled):
            self.generate()
        self.restart()
        self.assertFalse(self.generate()["complete"])
        self.assertEqual((self.cli.call_count, self.lab.call_count), (2, 1))

    def test_unmatched_report_has_no_invented_number_verification(self):
        self.replies = [delivery("仅有定性结论")]
        answer = self.generate()
        self.assertEqual(answer["runs"][-1]["report_check"], "unmatched")
        self.assertTrue(any("对照" in note for note in answer["checks"]))
        self.assertEqual(self.cli.call_count, 1)
