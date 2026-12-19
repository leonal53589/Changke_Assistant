"""Offline model contract and artifact tests. No LMS or AI network access."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import requests
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.shared import Mm
from PIL import Image

from homework_ai import ai_model, append_docx_report, generate


class TestGeneration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "交付"
        self.output.mkdir()
        env = patch.dict(os.environ, {"CHANGKE_AI_MODEL": "local",
                                     "CHANGKE_AI_BASE_URL": "http://127.0.0.1:8080/v1/"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        mock = patch("homework_ai.requests.Session")
        self.session = mock.start().return_value.__enter__.return_value
        self.addCleanup(mock.stop)
        self.response = self.session.post.return_value
        self.response.status_code = 200
        self.args = dict(title="实验", course="某课程", description="需求", materials=[],
                         context="课件资料", output=self.output, feedback="加入公式")

    def answer(self, files, complete=True, checks=None, archive=""):
        payload = {"complete": complete, "checks": checks or [], "files": files, "zip": archive}
        self.response.json.return_value = {"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"},
             "finish_reason": "stop"}]}

    def test_disabled_or_bad_endpoint_no_request(self):
        del os.environ["CHANGKE_AI_BASE_URL"]
        self.assertEqual(ai_model(), "")
        with self.assertRaises(ValueError):
            generate(**self.args)
        for url in ("http://cloud.example.com", "https://key@example.com/v1"):
            os.environ["CHANGKE_AI_BASE_URL"] = url
            with self.assertRaises(ValueError):
                generate(**self.args)
        self.session.post.assert_not_called()

    def test_default_provider_never_logs_key(self):
        del os.environ["CHANGKE_AI_BASE_URL"]
        os.environ["CHANGKE_AI_KEY"] = "test-credential"
        self.session.post.side_effect = requests.Timeout("test-credential")
        with self.assertRaises(RuntimeError) as error:
            generate(**self.args)
        self.assertNotIn("test-credential", str(error.exception))
        args, kwargs = self.session.post.call_args
        self.assertEqual(args[0], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer test-credential"})
        self.assertNotIn("test-credential", str(kwargs["json"]))
        self.assertFalse(kwargs["allow_redirects"])
        self.assertFalse(self.session.trust_env)

    def test_docx_pdf_and_code_packaged_without_execution(self):
        source = "raise RuntimeError('never execute model output')"
        self.answer([{"name": "报告.docx", "content": "# 实验\n## 公式\nx < 100"},
                     {"name": "实验.PDF", "content": "# 实验\nx < 100 & y > 30"},
                     {"name": "main.py", "content": source}], archive="实验.zip")
        result = generate(**self.args)
        self.assertEqual(result["files"], [self.output / "实验.zip"])
        self.assertTrue(result["complete"])
        self.assertIn("公式", result["preview"])
        with ZipFile(result["files"][0]) as z:
            doc = Document(io.BytesIO(z.read("报告.docx")))
            self.assertEqual(doc.paragraphs[1].text, "公式")
            self.assertTrue(z.read("实验.PDF").startswith(b"%PDF-"))
            self.assertEqual(z.read("main.py").decode(), source)
        args, kwargs = self.session.post.call_args
        self.assertEqual(args[0], "http://127.0.0.1:8080/v1/chat/completions")
        self.assertEqual(kwargs["headers"], {})
        self.assertNotIn("tools", kwargs["json"])
        prompt = json.loads(kwargs["json"]["messages"][1]["content"])
        for key in ("title", "course", "context", "description", "feedback"):
            self.assertEqual(prompt[key], self.args[key])

    def test_partial_work_and_missing_files(self):
        self.answer([{"name": "草稿.txt", "content": "推导"}], False, ["需实测"])
        result = generate(**self.args)
        self.assertFalse(result["complete"])
        self.assertEqual(result["checks"], ["需实测"])
        self.assertEqual(result["files"][0].read_text(), "推导")
        self.answer([], True)
        result = generate(**self.args)
        self.assertFalse(result["complete"])
        self.assertEqual(result["files"], [])

    def test_reject_bad_files_before_writing(self):
        good = {"name": "ok.py", "content": "pass"}
        cases = [{"name": name, "content": "bad"} for name in (
            "../x.txt", "C:\\test.txt", "abc\u202etxt.py", ".auth_state.json", "OK.py",
            "con.txt", "virus.exe", "报告.doc", "run.py:alt.txt")]
        cases.append({"name": "out.txt", "content": "   "})
        cases.append({"name": "result.json", "content": "{missing}"})
        cases.append({"name": "result.ipynb", "content": "{}"})
        for invalid in cases:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.answer([good, invalid])
                generate(**self.args)
        self.answer([good], archive="../escape.zip")
        with self.assertRaises(ValueError):
            generate(**self.args)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_does_not_follow_existing_symlink(self):
        target = self.root / "target"
        link = self.output / "file.txt"
        link.symlink_to(target)
        self.answer([{"name": "first.txt", "content": "first"}, {"name": "file.txt", "content": "test"}])
        with self.assertRaises(FileExistsError):
            generate(**self.args)
        self.assertFalse(target.exists())
        target.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            generate(**self.args)
        self.assertTrue(link.is_symlink())
        self.assertEqual(target.read_bytes(), b"original")
        self.assertFalse((self.output / "first.txt").exists())

    def test_existing_file_and_late_collision_are_not_overwritten(self):
        path = self.output / "file.txt"
        path.write_bytes(b"original")
        self.answer([{"name": path.name, "content": "test"}])
        with self.assertRaises(FileExistsError):
            generate(**self.args)
        # Simulate another writer creating the file immediately after preflight.
        stat = Path.lstat

        def before_creation(p):
            if p == path:
                raise FileNotFoundError
            return stat(p)

        with patch.object(Path, "lstat", before_creation), self.assertRaises(FileExistsError):
            generate(**self.args)
        self.assertEqual(path.read_bytes(), b"original")

    def test_bad_json_truncation_and_http_errors(self):
        self.answer([], complete="true")
        with self.assertRaises(ValueError):
            generate(**self.args)
        self.answer([{"name": "a.txt", "content": "ok"}])
        self.response.json.return_value["choices"][0]["finish_reason"] = "length"
        with self.assertRaises(ValueError):
            generate(**self.args)
        self.response.status_code = 302
        with self.assertRaisesRegex(RuntimeError, "302"):
            generate(**self.args)
        self.assertEqual(list(self.output.iterdir()), [])

    @patch("homework_ai.run_lab")
    def test_no_code_run_by_default(self, run_lab):
        self.response.json.return_value = {"choices": [
            {"message": {"content": json.dumps({"python": "print(5)"})}}]}
        with self.assertRaises(ValueError):
            generate(**self.args)
        run_lab.assert_not_called()

    @patch("homework_ai.run_lab")
    def test_same_name_data_uses_distinct_sources_and_runtime_aliases(self, run_lab):
        os.environ["CHANGKE_LAB_IMAGE"] = "my-lab:1"
        sample = self.root / "资料" / "data.csv"
        actual = self.root / "个人材料" / ("a" * 32) / "工程" / "data.csv"
        prior = self.root / "交付" / "v1" / "DATA.CSV"
        reserved = self.root / "资料" / "input-01.csv"
        for path, data in ((sample, b"1"), (actual, b"2"), (prior, b"3"), (reserved, b"4")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.args.update(materials=[sample, actual, prior, reserved])
        self.answer([{"name": "报告.txt", "content": "结果"}])
        self.response.json.side_effect = [
            {"choices": [{"message": {"content": json.dumps({"python": "print(2)"})}}]},
            self.response.json.return_value]
        run_lab.return_value = {"ok": True, "exit_code": 0, "stdout": "2", "error": ""}
        generate(**self.args)
        sent = json.loads(self.session.post.call_args_list[0].kwargs["json"]["messages"][1]["content"])
        inputs = run_lab.call_args.args[1]
        self.assertEqual(set(inputs), set(sent["lab_inputs"]))
        self.assertNotIn("data.csv", inputs)
        self.assertNotIn(str(self.root), str(sent["lab_sources"]))
        self.assertEqual({source: inputs[name] for name, source in sent["lab_sources"].items()},
                         {"作业附件 · data.csv": b"1", "个人材料 · 工程/data.csv": b"2",
                          "当前版本 · DATA.CSV": b"3", "作业附件 · input-01.csv": b"4"})

    @patch("homework_ai.run_lab")
    def test_experiment_feedback_and_record(self, run_lab):
        os.environ["CHANGKE_LAB_IMAGE"] = "my-lab:1"
        source = "print(2+3)"
        self.answer([{"name": "main.py", "content": source}, {"name": "报告.txt", "content": "5"}])
        self.response.json.side_effect = [
            {"choices": [{"message": {"content": json.dumps({"python": source})}}]},
            self.response.json.return_value]
        run_lab.return_value = {"ok": True, "exit_code": 0, "stdout": "5", "error": ""}
        result = generate(**self.args)
        run_lab.assert_called_once_with(source, {})
        self.assertEqual(self.session.post.call_count, 2)
        sent = json.loads(self.session.post.call_args.kwargs["json"]["messages"][1]["content"])
        self.assertEqual(sent["experiment"]["stdout"], "5")
        self.assertTrue(result["complete"])
        self.assertIn("运行成功", result["checks"][0])
        run, = result["runs"]
        self.assertEqual((run["kind"], run["source"], run["exit_code"]), ("experiment", "python", 0))
        self.assertTrue(run["verified"])
        self.assertEqual(run["output"], "5")
        self.assertIn("运行输出】\n5", result["preview"])
        self.assertEqual((self.output / "报告.txt").read_text(), "5")

    @patch("homework_ai.run_lab")
    def test_failure_or_mismatched_script_overrides_completion(self, run_lab):
        os.environ["CHANGKE_LAB_IMAGE"] = "my-lab:1"
        for ok in (True, False):
            source = "print(10)"
            name = "new.py" if ok else "main.py"
            self.answer([{"name": name, "content": "print(5)" if ok else source}])
            self.response.json.side_effect = [
                {"choices": [{"message": {"content": json.dumps({"python": source})}}]},
                self.response.json.return_value]
            run_lab.return_value = {"ok": ok, "stdout": "10" if ok else "",
                                    "error": "" if ok else "Timeout"}
            result = generate(**self.args)
            self.assertFalse(result["complete"])
            self.assertIn("不一致" if ok else "Timeout", "".join(result["checks"]))

    def test_docx_template_preserves_structure(self):
        template = self.root / "实验报告模板.docx"
        doc = Document()
        doc.add_heading("一、目的", 1)
        doc.add_paragraph().add_run("请填写").bold = True
        doc.add_table(rows=1, cols=2).cell(0, 0).text = "姓名"
        doc.save(template)
        self.args["materials"] = [template]
        self.answer([{"name": "报告.docx", "fill": {"p2": "内容", "t1r1c2p1": "测试"}}])
        result = generate(**self.args)
        self.assertIn("内容", result["preview"])
        self.assertIn("测试", result["preview"])
        updated = Document(result["files"][0])
        self.assertEqual(updated.paragraphs[0].text, "一、目的")
        self.assertTrue(updated.paragraphs[1].runs[0].bold)
        self.assertEqual(updated.paragraphs[1].text, "内容")
        self.assertEqual(updated.tables[0].cell(0, 1).text, "测试")
        self.assertEqual(Document(template).paragraphs[1].text, "请填写")

    def test_only_student_template_slots_can_be_filled(self):
        template = self.root / "实验模板.docx"
        doc = Document()
        doc.add_paragraph("一、学生成绩分析")
        doc.add_paragraph("请填写")
        doc.add_paragraph("二、指导教师评语：")
        doc.add_paragraph()
        row = doc.add_table(rows=1, cols=4).rows[0]
        row.cells[0].text = "姓名"
        row.cells[2].text = "成 绩："
        row.cells[3].text = "____"
        doc.save(template)
        self.args["materials"] = [template]
        for key in ("p3", "p4", "t1r1c3p1", "t1r1c4p1"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.answer([{"name": "报告.docx", "fill": {key: "优秀"}}])
                generate(**self.args)
        self.assertFalse(list(self.output.iterdir()))
        self.answer([{"name": "报告.docx", "fill": {"p2": "成绩分析方法", "t1r1c2p1": "测试"}}])
        result = generate(**self.args)
        task = json.loads(self.session.post.call_args.kwargs["json"]["messages"][1]["content"])
        self.assertEqual(set(task["template"]), {"p1", "p2", "t1r1c1p1", "t1r1c2p1"})
        saved = Document(result["files"][0])
        self.assertEqual(saved.paragraphs[3].text, "")
        self.assertEqual(saved.tables[0].cell(0, 3).text, "____")
        self.assertEqual(saved.tables[0].cell(0, 1).text, "测试")

    def test_student_analysis_can_include_scores_as_data(self):
        data = "# 分类模型对比\n| 模型 | Score | 得分 |\n| --- | --- | --- |\n| 线性 | 0.92 | 92 |"
        self.answer([{"name": "结果.docx", "content": data}])
        self.assertIn("0.92", generate(**self.args)["preview"])

    def test_rejects_eval_fields_in_generated_report_and_student_paragraphs(self):
        template = self.root / "模板.docx"
        doc = Document()
        doc.add_paragraph("正文")
        doc.save(template)
        self.args["materials"] = [template]
        for item in ({"content": "实验结果\n## 教师评语：优秀"},
                     {"content": "| 实验内容 | **教师评语及成绩** |\n| --- | --- |\n| 统计 | 100 |"},
                     {"fill": {"p1": "实验结果\n实验成绩：100"}}):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, "非学生填写"):
                self.answer([{"name": "报告.docx", **item}])
                generate(**self.args)
        self.assertFalse(list(self.output.iterdir()))

    def test_append_docx_jpeg_uses_existing_section_and_keeps_content(self):
        doc = Document()
        doc.add_paragraph("原始内容")
        doc.sections[-1].page_height = Mm(200)
        doc.sections[-1].top_margin = doc.sections[-1].bottom_margin = Mm(30)
        data = io.BytesIO()
        Image.new("RGB", (60, 500), color="#303030").save(data, "JPEG")
        warnings = append_docx_report(doc, "# 附录\n![图 2 实验数据](chart.jpg)", {"chart.jpg": data.getvalue()})
        self.assertFalse(warnings)
        self.assertEqual(doc.paragraphs[0].text, "原始内容")
        self.assertEqual(doc.paragraphs[-1].text, "图 2 实验数据")
        self.assertAlmostEqual(doc.inline_shapes[0].height.mm, 100, places=1)

    def test_docx_missing_chart_marks_output_incomplete_and_retains_text(self):
        self.answer([{"name": "实验报告.docx", "content": "实验结论\n![图 1](missing.png)"}])
        result = generate(**self.args)
        self.assertFalse(result["complete"])
        self.assertIn("图片引用", result["checks"][0])
        self.assertEqual(Document(result["files"][0]).paragraphs[0].text, "实验结论")

    def test_old_word_template_explicit_warning(self):
        self.args["materials"] = [self.root / "实验报告模板.doc"]
        self.answer([{"name": "草稿.docx", "content": "示例内容"}], complete=False)
        result = generate(**self.args)
        self.assertIn("旧版 DOC", result["checks"][0])
        self.assertFalse(result["complete"])

    def test_template_with_external_reference_not_reused(self):
        template = self.root / "报告.docx"
        doc = Document()
        doc.add_paragraph("原文")
        doc.part.relate_to("https://example.com", RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
        doc.save(template)
        self.args["materials"] = [template]
        self.answer([{"name": "新报告.docx", "content": "新内容"}])
        result = generate(**self.args)
        self.assertIn("未复用", result["checks"][0])
        with ZipFile(result["files"][0]) as z:
            self.assertNotIn(b"https://example.com", z.read("word/_rels/document.xml.rels"))
