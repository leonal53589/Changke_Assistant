"""Cross-module student workspace tests. No real accounts, providers, or submissions."""
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from homework_lms import Assignment, Attachment
from homework_service import HomeworkService
from homework_workspace import WorkspaceImport
from homework_workflow import _verified_files


def fake_generation(**args):
    out = args["output"]
    report, script = out / "分析.txt", out / "main.py"
    report.write_text("实验分析", encoding="utf-8")
    script.write_text("print(21)", encoding="utf-8")
    return dict(files=[report, script], complete=True, preview="旧预览不应代替本机内容",
                checks=["示例提示"], runs=[dict(source="codex", kind="check", verified=True,
                                             exit_code=0, command="python main.py", output="21")])


class StudentWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name).resolve()
        self.lms = Mock()
        self.lms.account.return_value = 71
        self.lms.courseware.return_value = []
        self.lms.detail.side_effect = lambda item: item

        def download(file, folder):
            path = folder / file.key / file.name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("清洗数据并计算均值。请附运行截图。", encoding="utf-8")
            return path
        self.lms.download.side_effect = download
        self.a = Assignment(1, 11, "统计学", "数据实验", "homework", "", "分析观测结果",
                            (Attachment(44, "实验指导书.txt", 0, "", True),))
        self.b = Assignment(2, 12, "编程", "程序设计", "homework", "", "编写程序")
        self.lms.todos.return_value = [self.a, self.b]
        self.models = [dict(id="demo-code", name="demo", efforts=["medium", "high"], default_effort="medium")]
        overrides = dict(CHANGKE_AI_MODEL="", CHANGKE_CODEX_MODEL="", CHANGKE_CODEX_EFFORT="",
                         DEEPSEEK_API_KEY="", CHANGKE_DEEPSEEK_KEY="")
        for setting in (patch.dict(os.environ, overrides), patch("homework_service.HomeworkLMS", return_value=self.lms),
                        patch("homework_codex.detect", return_value=(True, "已登录")),
                        patch("homework_gemini.detect", return_value=(False, "未登录")),
                        patch("homework_models.catalog", return_value=(self.models, "")),
                        patch("requests.Session.send", side_effect=AssertionError("unexpected HTTP request"))):
            setting.start()
            self.addCleanup(setting.stop)
        self.code = self.start("homework_codex.generate", side_effect=fake_generation)
        self.text = self.start("homework_engines.generate", side_effect=fake_generation)
        self.submit = self.start("homework_workflow.LiveSubmission")
        self.service = self.open()
        self.flow = self.service.workflow
        self.act("sync")

    def tearDown(self):
        self.submit.assert_not_called()

    def start(self, name, **kwargs):
        p = patch(name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def open(self):
        service = HomeworkService(None, 71, directory=self.local)
        self.addCleanup(service.close)
        return service

    def task(self, item=None):
        return next(t for t in self.service.state()["tasks"] if t["id"] == (item or self.a).id)

    def act(self, action, item=None, value="", error=None):
        args = (item.id, self.task(item)["version"], value) if item else ()
        result = self.service.action(action, *args)
        self.assertTrue(result["success"], result)
        worker = self.service._worker
        if worker:
            worker.join(timeout=8)
        state = self.service.state()
        self.assertFalse(state["busy"])
        if error:
            self.assertIn(error, state["error"])
        else:
            self.assertFalse(state["error"], state["error"])

    def test_guide_and_personal_evidence_do_not_enter_unattended_requests(self):
        task = self.task()
        self.assertIn("计算均值", str(task["analysis"]["steps"]))
        self.assertIn("截图", str(task["analysis"]["missing"]))
        folder = self.local / "实验工程"
        folder.mkdir()
        (folder / "run.log").write_text("Observed result: 26", encoding="utf-8")
        (folder / "实验.ipynb").write_text(json.dumps(dict(cells=[
            dict(cell_type="code", source=["print('example')"], outputs=[
                dict(output_type="execute_result", data={"text/plain":"notebook-value",
                                                          "text/html":"omitted-script"})])],
            metadata={"secret":"unrelated-meta"})), encoding="utf-8")
        self.act("import_files", self.a, WorkspaceImport("project", (folder,)))
        self.assertEqual(len(self.task()["personal"]), 2)
        self.assertFalse(self.service.action("prepare_selected", {self.a.id:self.task()["version"]})["success"])
        self.act("auto_generate_on")
        self.assertEqual(self.code.call_count, 1)
        self.assertEqual(self.code.call_args.kwargs["title"], self.b.title)
        self.assertEqual(self.task()["status"], "ready")
        self.act("generate", self.a)
        args = self.code.call_args.kwargs
        self.assertIn("实验工程/run.log", args["context"])
        self.assertIn("Observed result: 26", args["context"])
        self.assertIn("notebook-value", args["context"])
        self.assertNotIn("omitted-script", args["context"])
        self.assertNotIn("unrelated-meta", args["context"])
        self.assertEqual(self.task()["runs"][0]["output"], "21")
        self.act("remove_personal", self.a, "0")
        self.assertEqual(len(self.task()["personal"]), 1)
        self.assertEqual(self.task()["status"], "generated")
        self.assertTrue((folder / "run.log").exists())

    def test_revision_reads_selected_current_bytes_not_old_preview(self):
        self.act("generate", self.a)
        before = self.task()
        folder = Path(before["folder"])
        edited = folder / before["files"][1]
        edited.write_text("print(387)", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "变化"):
            _verified_files(folder, before)
        self.act("revise", self.a, json.dumps(dict(indices=[1], feedback="修改说明")))
        args = self.code.call_args.kwargs
        self.assertIn("print(387)", args["context"])
        self.assertNotIn("旧预览", args["context"])
        self.assertNotIn("实验分析", args["context"])
        self.assertEqual(args["materials"][-1], edited)
        self.assertEqual(args["template_sources"], args["materials"][:1])
        self.assertEqual(edited.read_text(encoding="utf-8"), "print(387)")
        self.assertNotEqual(before["files"], self.task()["files"])
        self.act("revise", self.a, json.dumps(dict(indices=[], feedback="重写")))
        self.assertNotIn("print(21)", self.code.call_args.kwargs["context"])

    def test_manual_edits_get_an_independent_snapshot_without_stale_run_results(self):
        self.act("generate", self.a)
        first = self.task()
        self.assertFalse(first["files_changed"])
        edited = Path(first["folder"]) / first["files"][1]
        edited.write_text("print(18)", encoding="utf-8")
        self.assertTrue(self.task()["files_changed"])
        self.act("revise", self.a, '{"indices":[1],"feedback":"增加结果分析"}')
        self.assertFalse(self.task()["files_changed"])
        self.assertEqual(self.task()["history"][0]["model"], "本人修改")
        edited.write_text("print(19)", encoding="utf-8")
        self.act("restore", self.a, first["version"])
        restored = self.task()
        self.assertEqual(restored["runs"], [])
        self.assertFalse(restored["files_changed"])
        self.assertEqual(_verified_files(Path(restored["folder"]), restored)["main.py"], b"print(18)")

    def test_cannot_charge_for_a_selected_file_omitted_from_text_context(self):
        self.act("generate", self.a)
        draft = self.task()
        (Path(draft["folder"]) / draft["files"][0]).write_text("   ", encoding="utf-8")
        self.assertTrue(self.service.set_deepseek_key("fake-local-key")["success"])
        self.act("task_ai", self.a, json.dumps(dict(engine="deepseek", model="deepseek-flash", effort="high")))
        self.act("revise", self.a, '{"indices":[0],"feedback":"改写报告"}')
        self.text.assert_not_called()
        self.assertEqual(self.task()["files"], draft["files"])
        self.assertIn("未能读取所选文件", self.task()["last_error"])

    @patch("homework_materials._run", return_value=b"\x0c")
    def test_deselecting_a_previous_scan_clears_its_transcription_requirement(self, _):
        scan = self.local / "扫描版.pdf"
        scan.write_bytes(b"%PDF-synthetic")
        self.act("import_files", self.a, WorkspaceImport("final", (scan,)))
        self.assertTrue(self.service.set_deepseek_key("fake-local-key")["success"])
        self.act("task_ai", self.a, json.dumps(dict(engine="deepseek", model="deepseek-flash", effort="high")))
        self.act("revise", self.a, '{"indices":[0],"feedback":"改写报告"}')
        self.text.assert_not_called()
        self.assertFalse(self.task()["has_images"])
        self.assertEqual(self.task()["scanned_files"], self.task()["files"])
        self.act("revise", self.a, '{"indices":[],"feedback":"从头开始"}')
        self.text.assert_called_once()
        self.assertFalse(self.task().get("scanned_files"))

    def test_final_set_is_immutable_and_history_recovers_its_own_evidence(self):
        self.act("generate", self.a)
        original = self.task()
        self.act("select_final", self.a, "[0]")
        chosen = self.task()
        self.assertTrue(chosen["finalized"])
        self.assertEqual(chosen["runs"], [])
        self.assertEqual(set(_verified_files(Path(chosen["folder"]), chosen)), {"分析.txt"})
        self.act("sync")
        self.assertTrue(self.task()["finalized"])
        self.act("restore", self.a, original["version"])
        self.assertFalse(self.task()["finalized"])
        self.assertEqual(self.task()["runs"], original["runs"])
        self.act("restore", self.a, chosen["version"])
        self.assertTrue(self.task()["finalized"])
        self.assertFalse(self.task()["runs"])

    def test_explicit_course_opt_in_skips_other_courses_and_manual_stays_manual(self):
        self.act("course_policy", self.a, "auto")
        self.code.assert_not_called()
        self.assertFalse(self.service.state()["auto_generate"])
        self.act("sync")
        self.assertEqual(self.task()["status"], "generated")
        self.assertEqual(self.task(self.b)["status"], "ready")
        self.act("course_policy", self.b, "manual")
        self.act("auto_generate_on")
        self.code.assert_called_once()
        self.act("auto_generate_off")
        self.assertEqual(self.task()["course_policy"], "manual")
        self.act("course_policy", self.b, "inherit")
        self.act("auto_generate_on")
        self.assertEqual(self.code.call_count, 2)
        self.assertEqual(self.open().state()["course_policies"], {"1":"manual"})

    def test_mixed_providers_use_per_task_choices_across_resync(self):
        self.assertTrue(self.service.set_deepseek_key("fake-local-key")["success"])
        override = dict(engine="deepseek", model="deepseek-flash", effort="high")
        self.act("task_ai", self.a, json.dumps(override))
        self.act("task_ai", self.b, json.dumps(dict(engine="codex", model="demo-code", effort="mid")))
        self.lms.todos.return_value = [replace(self.a, description="分析观测结果与极差"), self.b]
        self.act("auto_generate_on")
        self.text.assert_called_once()
        self.assertEqual(self.text.call_args.kwargs["model"], "deepseek-flash")
        self.assertEqual(self.text.call_args.kwargs["effort"], "high")
        self.assertEqual(self.code.call_args.kwargs["model"], "demo-code")
        self.assertEqual(self.code.call_args.kwargs["effort"], "medium")
        self.assertEqual(self.task()["ai_override"], override)
        self.assertNotIn("fake-local-key", self.flow.index.read_text(encoding="utf-8"))
        self.assertFalse(next(t for t in self.open().state()["tasks"] if t["id"] == self.a.id)["effective_ai"]["ready"])
        self.act("task_ai", self.a, "{}")
        self.assertIsNone(self.task()["ai_override"])
        self.assertEqual(self.task()["effective_ai"]["engine"], "codex")

    def test_no_billing_when_invalid_model_or_stale_version(self):
        version = self.task()["version"]
        model = dict(engine="codex", model="demo-code", effort="high")
        for action, value in (("task_ai", dict(model, effort="ultra")), ("task_ai", dict(model, key="secret")),
                              ("revise", dict(indices=[-1])), ("revise", dict(indices=[False]))):
            self.assertFalse(self.service.action(action, self.a.id, version, json.dumps(value))["success"])
        self.act("task_ai", self.a, json.dumps(model))
        self.assertFalse(self.service.action("task_ai", self.a.id, version, "{}")["success"])
        self.models.clear()
        self.assertFalse(self.task()["effective_ai"]["ready"])
        self.assertFalse(self.service.action("generate", self.a.id, self.task()["version"])["success"])
        self.act("course_policy", self.a, "auto")
        self.act("sync")
        self.code.assert_not_called()
        self.text.assert_not_called()

    def test_global_off_blocks_automatic_but_allows_explicit_single_override(self):
        self.act("course_policy", self.a, "auto")
        self.act("engine_off")
        self.assertEqual(self.task()["course_policy"], "manual")
        self.act("task_ai", self.a, json.dumps({"engine":"codex"}))
        self.act("sync")
        self.code.assert_not_called()
        self.act("generate", self.a)
        self.code.assert_called_once()
