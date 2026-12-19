"""Student-facing requirement prompts and actual, bounded execution records."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document

from homework_codex import _Events
from homework_evidence import analyze, extract_requirements, run_record


class RequirementsTests(unittest.TestCase):
    def test_local_guides_are_bounded_and_filtered(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            doc = Document()
            doc.add_paragraph("实验要求")
            doc.add_paragraph("1. 读取数据集并绘制直方图。2. 请提交 PDF。")
            doc.add_paragraph("请记录 API_KEY=private-example")
            doc.add_paragraph("请参考 https://media.example/x?signature=private-example")
            doc.save(root / "实验指导书.docx")
            (root / "要求.md").write_text("请提交源码。\n" * 500, encoding="utf-8")
            (root / "ignored.py").write_text("请打印私密数据", encoding="utf-8")
            (root / "link.md").symlink_to(root / "ignored.py")
            result = extract_requirements(sorted(root.iterdir()))
            self.assertIn("读取数据集并绘制直方图", result)
            self.assertIn("请提交 PDF", result)
            self.assertEqual(result.count("请提交源码"), 1)
            self.assertNotIn("私密", result)
            self.assertNotIn("private-example", result)
            self.assertNotIn("media.example", result)
            self.assertLessEqual(len(result), 3200)

    def test_unreadable_inputs_never_prevent_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("作业.pdf", "要求.pdf", "实验说明.pdf"):
                (root / name).write_bytes(b"bad")
            with patch("homework_evidence._read", side_effect=RuntimeError("private")) as read:
                self.assertEqual(extract_requirements(list(root.iterdir())), "")
                self.assertEqual(read.call_count, 1)

    def test_hints_use_both_guides_and_student_evidence(self):
        task = dict(title="数据分析实验", description="1. 使用实验数据，绘制折线图；2. 附上运行截图。",
                    requirements_text="（3）按模板提交 DOCX 和 PDF。", materials=[], files=[])
        plan = analyze(task)
        self.assertEqual(plan["formats"], ["DOCX", "PDF"])
        self.assertEqual(plan["steps"], ["使用实验数据，绘制折线图", "附上运行截图", "按模板提交 DOCX 和 PDF"])
        for keyword in ("截图", "数据文件", "模板"):
            self.assertIn(keyword, str(plan["missing"]))
        task.update(personal=["实验数据.csv", "串口截图.jpg"], materials=["附件/模板.docx"])
        self.assertEqual(analyze(task)["missing"], [])

    def test_no_artificial_success_or_redundant_evidence_for_optional_files(self):
        task = dict(description="无需截图，不要求提交 Word，提交 PDF。运行算法后输出预测结果。",
                    status="generated", files=["交付/a/预测结果.csv"], checks=["自述所有测试通过"])
        plan = analyze(task)
        self.assertEqual(plan["formats"], ["PDF"])
        self.assertEqual(plan["artifacts"], ["预测结果.csv"])
        self.assertNotIn("截图", str(plan["missing"]))
        self.assertIn("没有自动验证记录", str(plan["missing"]))
        task.update(runs=[run_record("codex", "check", "echo CHANGKE_CHECK", "wrong", 1)])
        self.assertIn("未通过", str(analyze(task)["missing"]))
        task["runs"].append(run_record("codex", "check", "echo CHANGKE_CHECK", "ok", 0))
        self.assertFalse(analyze(task)["missing"])

    def test_failure_prompts_do_not_include_credentials(self):
        data = analyze(dict(status="blocked", checks=["缺少数据文件", "缺少 API_KEY=private-example"]))
        self.assertIn("缺少数据文件", data["missing"])
        self.assertNotIn("private-example", str(data))


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.events = _Events(lambda message: None)
        self.events.completed = True
        self.events.last = json.dumps(dict(complete=True, checks=["运行成功"], zip="", files=[]))

    def command(self, command, output, code):
        item = dict(type="command_execution", command=command, aggregated_output=output, exit_code=code)
        self.events.consume(json.dumps(dict(type="item.completed", item=item)).encode())

    def test_records_come_from_event_stream_and_ignore_model_claims(self):
        self.assertEqual(self.events.result(0)["runs"], [])
        self.command("cat input/task.json", "private task", 0)
        self.command("echo CHANGKE_CHECK && python main.py", "CHANGKE_CHECK\naccuracy=0.91", 0)
        report, check = self.events.result(0)["runs"]
        self.assertEqual(report["kind"], "command")
        self.assertFalse(report["verified"])
        self.assertNotIn("private task", str(report))
        self.assertEqual(check["source"], "codex")
        self.assertEqual(check["kind"], "check")
        self.assertEqual(check["output"], "accuracy=0.91")
        self.assertTrue(check["verified"])
        self.command("echo CHANGKE_CHECK && python main.py", "CHANGKE_CHECK\ntest failed", 2)
        manifest = self.events.result(0)
        self.assertFalse(manifest["complete"])
        self.assertEqual(manifest["runs"][-1]["exit_code"], 2)
        self.assertFalse(manifest["runs"][-1]["verified"])

    def test_limits_and_redacts_real_logs(self):
        self.command("echo CHANGKE_CHECK && python /tmp/private-user/check.py",
                     "CHANGKE_CHECK\nCookie: private-cookie\nC:\\private-user\\data.csv\n"
                     "https://host.example/path?sig=private-token\nresult=8\n" + "z" * 9000, 0)
        for idx in range(23):
            self.command("cat input/task.json", "private", idx)
        result = self.events.result(0)
        self.assertEqual(len(result["runs"]), 12)
        self.assertNotIn("private", str(result))
        self.assertIn("result=8", str(result))
        self.assertTrue(result["runs"][0]["truncated"])
        self.assertLessEqual(len(result["runs"][0]["output"]), 3200)

    def test_non_marker_and_invalid_status_are_not_verification(self):
        self.command("echo CHANGKE_CHECK", "CHANGKE_CHECK_TWICE\nwrong", 0)
        self.command("echo CHANGKE_CHECK", "CHANGKE_CHECK\nwrong", False)
        runs = self.events.result(0)["runs"]
        self.assertFalse(any(r["verified"] for r in runs))
        self.assertIsNone(runs[-1]["exit_code"])

    def test_marker_only_and_empty_checks_never_verify_a_program(self):
        self.events.last = json.dumps(dict(complete=True, checks=["自述成功"], zip="", files=[
            dict(name="main.py", source="main.py", format="text")]))
        for command, result in (
                ("echo CHANGKE_CHECK", ""),
                ("echo CHANGKE_CHECK && echo success", "success"),
                ("echo CHANGKE_CHECK && python main.py", ""),
                ("Write-Output 'CHANGKE_CHECK'; Write-Host 'ok'", "ok")):
            with self.subTest(command=command):
                self.command(command, "CHANGKE_CHECK\n" + result, 0)
                manifest = self.events.result(0)
                self.assertFalse(manifest["complete"])
                self.assertFalse(manifest["runs"][-1]["verified"])
                self.assertEqual(manifest["runs"][-1]["output"], result)
        for command in ("/bin/bash -lc 'echo CHANGKE_CHECK && python main.py'",
                        "Write-Output 'CHANGKE_CHECK'; & $env:CHANGKE_PYTHON main.py"):
            self.command(command, "CHANGKE_CHECK\r\n42", 0)
            self.assertTrue(self.events.result(0)["complete"])
