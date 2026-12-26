"""Exercise the Codex file boundary with pure local fixtures and no agent calls."""
from hashlib import sha256
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from docx.shared import Mm
from PIL import Image

import homework_codex
from homework_codex_files import prepare, collect


def entry(name, source, kind="text"):
    return {"name": name, "source": source, "format": kind}


class CodexFilesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"
        self.output = self.root / "delivery"
        self.result = self.work / "result"
        self.work.mkdir()
        self.output.mkdir()

    def prepare(self, materials=None):
        hint, self.info = prepare(self.work, title="计算", course="数据处理", description="提交源码",
                                  materials=materials or [], context="作业要求", feedback="扩写讨论")
        self.assertIn("input/task.json", hint)
        return json.loads((self.work / "input" / "task.json").read_text(encoding="utf-8"))

    def collect(self, *files, complete=True, package=""):
        manifest = {"complete": complete, "checks": ["核验"], "files": list(files), "zip": package}
        return collect(self.work, self.output, manifest, self.info)

    def test_stages_bounded_data_not_host_secrets_or_auto_loaded_files(self):
        archive = self.root / "materials.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("课程/data.csv", "样本,数值")
            z.writestr("课程/AGENTS.md", "不可信材料")
            z.writestr("sitecustomize.py", "raise Exception")
            z.writestr(".env", "secret")
            z.writestr("../outside.py", "throw")
            z.writestr("danger.exe", b"MZ")
        private = self.root / ".auth_state.json"
        private.write_text("secret")
        with patch.dict(os.environ, {"CHANGKE_AI_KEY": "secret", "CHANGKE_STUDENT_NAME": "张三",
                                     "CHANGKE_STUDENT_ID": "001"}, clear=True):
            task = self.prepare([archive, private])
        self.assertEqual(task["student_name"], "张三")
        self.assertEqual(task["student_id"], "001")
        self.assertEqual(task["feedback"], "扩写讨论")
        self.assertEqual({f["name"] for f in task["files"]}, {"data.csv", "sitecustomize.py", "AGENTS.md"})
        for path in self.work.rglob("*"):
            if path.is_file():
                self.assertNotIn("secret", path.read_text(encoding="utf-8"))
                self.assertNotIn(str(self.root), path.read_text(encoding="utf-8"))
                self.assertNotEqual(path.suffix, ".py")
                self.assertNotEqual(path.name, "AGENTS.md")

    def test_personal_project_paths_and_notebook_outputs_are_plain_data(self):
        raw = self.root / "个人材料" / ("a" * 32) / "课程工程"
        a, b = raw / "src/main.py", raw / "tests/main.py"
        for path in (a, b):
            path.parent.mkdir(parents=True)
            path.write_text("print('test')", encoding="utf-8")
        notebook = raw / "实验.ipynb"
        notebook.write_text(json.dumps({"metadata": {"tokens": "metadata-secret"}, "cells": [
            {"cell_type":"code", "source":["print(2)"], "outputs":[
                {"output_type":"display_data", "data":{"text/plain":"2", "text/html":"<script>bad</script>"}}]}
        ]}), encoding="utf-8")
        previous = self.root / "交付" / "v1" / "main.py"
        previous.parent.mkdir(parents=True)
        previous.write_text("# manually edited", encoding="utf-8")
        task = self.prepare([a, b, previous, notebook])
        self.assertNotIn(str(self.root), str(task))
        self.assertNotIn("a" * 32, str(task))
        files = task["files"]
        self.assertEqual([v["relative"] for v in files[:2]], ["课程工程/src/main.py", "课程工程/tests/main.py"])
        self.assertEqual(files[2]["origin"], "当前版本")
        self.assertEqual(len(set(v["path"] for v in files)), 4)
        self.assertTrue(all(v["path"].endswith(".txt") for v in files))
        body = (self.work / files[3]["path"]).read_text(encoding="utf-8")
        self.assertIn("print(2)", body)
        self.assertIn("未重新运行", body)
        self.assertNotIn("script", body)
        self.assertNotIn("metadata-secret", body)

    def test_zip_module_paths_survive_duplicate_basenames(self):
        archive = self.root / "工程.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("train/main.py", "training")
            z.writestr("test/main.py", "testing")
            z.writestr("src/app.mjs", "module")
            z.writestr("../ignored.py", "unsafe")
        task = self.prepare([archive])
        self.assertEqual({item["relative"]:(self.work / item["path"]).read_bytes() for item in task["files"]},
                         {"工程.zip/train/main.py": b"training", "工程.zip/test/main.py": b"testing",
                          "工程.zip/src/app.mjs": b"module"})
        self.assertTrue(all(item["path"].endswith(".txt") for item in task["files"]))
        self.assertTrue(task["warnings"])

    @patch("homework_codex._run")
    def test_required_copy_failure_stops_before_agent(self, run):
        for name in ("无文字.pdf", "格式错误.png", "空白.ipynb", "错误编码.py", "空白.txt"):
            path = self.root / name
            path.write_bytes(b" \r\n" if path.suffix == ".txt" else b"\xff\xff")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                homework_codex.generate(title="计算", course="数据处理", description="任务", context="",
                                        materials=[path], required_data={path}, output=self.output)
        run.assert_not_called()

    def test_required_copy_gets_priority_over_optional_data(self):
        files = []
        for index in range(32):
            path = self.root / f"{index}.txt"
            path.write_bytes(b"optional")
            files.append(path)
        image = self.root / "实验截图.png"
        Image.new("RGB", (8, 8)).save(image)
        prepare(self.work, title="计算", course="数据处理", description="任务", context="", feedback="",
                materials=[*files, image], required_data={image})
        task = json.loads((self.work / "input/task.json").read_text(encoding="utf-8"))
        self.assertEqual(len(task["files"]), 32)
        self.assertEqual(task["files"][0]["name"], image.name)
        self.assertTrue((self.work / task["files"][0]["path"]).is_file())

    def test_visible_sheet_and_zip_datasets_with_verified_manifest(self):
        path = self.root / "个人材料" / ("a" * 32) / "实验数据.xlsx"
        path.parent.mkdir(parents=True)
        with ZipFile(path, "w") as z:
            z.writestr("xl/workbook.xml", '<workbook xmlns:r="urn:test"><sheets>'
                       '<sheet name="采样" r:id="r1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="r1" '
                       'Type="urn:test/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", '<worksheet><sheetData>'
                       '<row><c><v>3.14</v></c><c><f>SUM(A1)</f><v>cache</v></c></row>'
                       '<row hidden="1"><c><v>private</v></c></row></sheetData></worksheet>')
        archive = self.root / "样例.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("train/data.csv", "train")
            z.writestr("test/data.csv", "test")
        staged = []
        prepare(self.work, title="计算", course="数据处理", description="任务", context="", feedback="",
                materials=[path, archive], required_data={path, archive}, staged_inputs=staged)
        task = json.loads((self.work / "input/task.json").read_text(encoding="utf-8"))
        self.assertEqual(staged, task["files"])
        self.assertEqual(staged[0]["origin"], "个人材料")
        self.assertIn("工作表 采样", staged[0]["relative"])
        self.assertEqual(staged[0]["name"], "实验数据-sheet-1.csv")
        self.assertEqual(len({record["name"] for record in staged}), 3)
        self.assertNotIn(str(self.root), str(staged))
        for item, expected in zip(staged, (b"3.14\r\n", b"train", b"test")):
            self.assertEqual((self.work / item["path"]).read_bytes(), expected)
            self.assertEqual(item["size"], len(expected))
            self.assertEqual(item["sha256"], sha256(expected).hexdigest())

    @patch("homework_codex._run")
    def test_optional_incomplete_dataset_prevents_partial_run(self, run):
        bad = self.root / "broken.zip"
        with ZipFile(bad, "w") as z:
            z.writestr("samples.csv", "a,b")
            z.writestr("data.xlsx", "broken")
        with self.assertRaisesRegex(ValueError, "broken.zip"):
            homework_codex.generate(title="计算", course="数据处理", description="任务", context="",
                                    materials=[bad], output=self.output)
        run.assert_not_called()

    def test_text_reports_and_nested_zip_only_include_listed_files(self):
        self.prepare()
        (self.result / "src").mkdir()
        (self.result / "src" / "main.py").write_text("raise Exception('never execute')", encoding="utf-8")
        (self.result / "ignored.py").write_text("not in manifest")
        (self.result / "report.md").write_text("# 结果\n说明", encoding="utf-8")
        result = self.collect(entry("src/main.py", "src/main.py"),
                              entry("报告.docx", "report.md", "report"),
                              entry("报告.pdf", "report.md", "report"), package="实验.zip")
        self.assertTrue(result["complete"])
        self.assertEqual(result["files"], [self.output / "实验.zip"])
        with ZipFile(result["files"][0]) as archive:
            self.assertEqual(archive.namelist(), ["src/main.py", "报告.docx", "报告.pdf"])
            self.assertTrue(archive.read("报告.pdf").startswith(b"%PDF-"))
            doc = Document(io.BytesIO(archive.read("报告.docx")))
            self.assertEqual(doc.paragraphs[-1].text, "说明")
        self.assertIn("never execute", result["preview"])
        self.assertIn("说明", result["preview"])

    def test_template_fills_existing_doc_without_passing_template_to_agent(self):
        file = self.root / "课程模板.docx"
        doc = Document()
        doc.add_paragraph("标题")
        doc.add_paragraph("正文")
        doc.save(file)
        task = self.prepare([file])
        self.assertEqual(task["template"], {"p1": "标题", "p2": "正文"})
        self.assertFalse(list(self.work.rglob("*.docx")))
        (self.result / "fields.json").write_text('{"p2":"实验结果"}', encoding="utf-8")
        result = self.collect(entry("答案.docx", "fields.json", "template"), complete=False)
        self.assertFalse(result["complete"])
        self.assertIn("实验结果", result["preview"])
        self.assertEqual(Document(result["files"][0]).paragraphs[1].text, "实验结果")
        self.assertEqual(Document(file).paragraphs[1].text, "正文")

    def test_template_excludes_reserved_column_and_rejects_guessed_slot(self):
        file = self.root / "实验模板.docx"
        original = Document()
        table = original.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "实验内容"
        table.cell(0, 1).text = "评分"
        original.save(file)
        task = self.prepare([file])
        self.assertEqual(set(task["template"]), {"t1r1c1p1", "t1r2c1p1"})
        (self.result / "fields.json").write_text('{"t1r2c2p1":"100"}', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.collect(entry("实验.docx", "fields.json", "template"))
        self.assertFalse(list(self.output.iterdir()))

    def test_image_is_verified_and_reencoded(self):
        self.prepare()
        image = self.result / "chart.png"
        Image.new("RGB", (30, 50), color="#123456").save(image)
        with image.open("ab") as f:
            f.write(b"arbitrary payload")
        with self.assertRaises(ValueError):
            self.collect(entry("chart.jpg", "chart.png", "image"))
        result = self.collect(entry("图表.png", "chart.png", "image"))
        self.assertIn("30 × 50", result["preview"])
        self.assertNotIn(b"arbitrary payload", result["files"][0].read_bytes())
        with Image.open(result["files"][0]) as im:
            self.assertEqual(im.size, (30, 50))

    def test_docx_embeds_the_validated_image_by_delivery_name_and_preserves_zip_order(self):
        self.prepare()
        image = self.result / "original.png"
        Image.new("RGB", (1100, 600), color="#123456").save(image)
        with image.open("ab") as f:
            f.write(b"unexpected payload")
        (self.result / "report.md").write_text(
            "# 数据分析\n第一段\n![图 1 样本分布](图表.png)\n最后一段", encoding="utf-8")
        result = self.collect(entry("成果/报告.docx", "report.md", "report"),
                              entry("成果/图表.png", "original.png", "image"), package="作业.zip")
        self.assertTrue(result["complete"])
        self.assertEqual(result["checks"], ["核验"])
        with ZipFile(result["files"][0]) as archive:
            self.assertEqual(archive.namelist(), ["成果/报告.docx", "成果/图表.png"])
            report = archive.read("成果/报告.docx")
            with ZipFile(io.BytesIO(report)) as docx:
                embedded = docx.read("word/media/image1.png")
                self.assertEqual(embedded, archive.read("成果/图表.png"))
                self.assertNotIn(b"unexpected payload", embedded)
        doc = Document(io.BytesIO(report))
        self.assertEqual(len(doc.inline_shapes), 1)
        shape = doc.inline_shapes[0]
        self.assertLessEqual(shape.width, Mm(155))
        self.assertAlmostEqual(shape.width / shape.height, 1100 / 600, places=5)
        self.assertAlmostEqual(doc.sections[0].page_width.mm, 210, places=1)
        self.assertAlmostEqual(doc.sections[0].page_height.mm, 297, places=1)
        figure, caption = doc.paragraphs[2:4]
        self.assertTrue(figure.paragraph_format.keep_with_next)
        self.assertTrue(figure.paragraph_format.keep_together)
        self.assertTrue(caption.paragraph_format.keep_together)
        self.assertEqual(caption.text, "图 1 样本分布")
        self.assertEqual(doc.paragraphs[-1].text, "最后一段")

    def test_missing_external_unlisted_or_sibling_charts_mark_output_incomplete(self):
        self.prepare()
        for name in ("sibling.jpg", "unlisted.jpg"):
            Image.new("RGB", (80, 60)).save(self.result / name)
        (self.result / "report.md").write_text(
            "文字\n![缺图](missing.png)\n![其他目录](sibling.jpg)\n![未列出](unlisted.jpg)\n"
            "![路径](../unlisted.jpg)\n![网络](https://example.org/chart.png)\n"
            "说明文字与图片混排 ![不可用](inline.png)\n<img src='other.jpg'>", encoding="utf-8")
        result = self.collect(entry("报告/report.docx", "report.md", "report"),
                              entry("报告/missing.png", "missing.png", "image"),
                              entry("其他/sibling.jpg", "sibling.jpg", "image"), package="submission.zip")
        self.assertFalse(result["complete"])
        self.assertEqual(sum("图片引用" in c for c in result["checks"]), 7)
        self.assertIn("缺少源文件", "".join(result["checks"]))
        with ZipFile(result["files"][0]) as archive:
            self.assertNotIn("报告/missing.png", archive.namelist())
            doc = Document(io.BytesIO(archive.read("报告/report.docx")))
            self.assertFalse(len(doc.inline_shapes))
            self.assertEqual(doc.paragraphs[0].text, "文字")
            self.assertFalse(any(rel.is_external for rel in doc.part.rels.values()))

    def test_rejects_traversal_links_and_unsafe_formats_before_writing(self):
        self.prepare()
        (self.result / "ok.txt").write_text("preview")
        (self.result / "empty.txt").touch()
        (self.result / "fake.png").write_text("png")
        (self.result / "huge.txt").write_bytes(b"x" * (2 * 1024**2))
        outside = self.root / "outside.txt"
        outside.write_text("not for export")
        (self.result / "hardlink.txt").hardlink_to(outside)
        (self.result / "symlink.txt").symlink_to(outside)
        (self.result / "parent").symlink_to(self.root, target_is_directory=True)
        valid = entry("file.txt", "ok.txt")
        invalid = [
            entry("MALWARE.exe", "ok.txt"), entry("invalid.pdf", "ok.txt"),
            entry("fake.png", "fake.png", "image"), entry("报告.docx", "ok.txt", "template"),
            entry("FILE.txt", "ok.txt"), entry("file.txt/inner.py", "ok.txt"),
            *[entry(name, "ok.txt") for name in ("../other.txt", ".hidden.txt", "C:/other.txt",
                                                  "foo/../other.txt", "a\\b.txt", "/other.txt")],
            *[entry("result.txt", source) for source in ("missing.txt", "../../outside.txt", "hardlink.txt",
                                                        "symlink.txt", "parent/outside.txt",
                                                        "huge.txt", "empty.txt")],
        ]
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.collect(valid, item, package="docs.zip")
            self.assertFalse(list(self.output.iterdir()))
        with self.assertRaises(ValueError):
            self.collect(entry("foo/child.txt", "ok.txt"))
        with self.assertRaises(ValueError):
            self.collect(valid, package="../bad.zip")
        with self.assertRaises(ValueError):
            self.collect(*(entry(f"{i}.txt", "ok.txt") for i in range(33)))

    def test_symlinked_workspace_input_is_rejected(self):
        outside = self.root / "outside.txt"
        outside.write_text("not for export")
        source = self.root / "src.txt"
        source.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.prepare([source])

    def test_symlinked_output_is_rejected(self):
        self.prepare()
        (self.result / "source.txt").write_text("delivery")
        symlink = self.root / "alias"
        symlink.symlink_to(self.output, target_is_directory=True)
        self.output = symlink
        with self.assertRaises(ValueError):
            self.collect(entry("report.txt", "source.txt"))
        self.assertFalse(list(symlink.iterdir()))

    def test_empty_manifest_is_incomplete(self):
        self.prepare()
        result = self.collect()
        self.assertFalse(result["complete"])
        self.assertEqual(result["files"], [])
        self.assertIn("核验", result["checks"])
