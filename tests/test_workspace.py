"""Student-side files and previews, entirely local fixtures."""
from hashlib import sha256
import importlib.util
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock
from zipfile import ZipFile

from docx import Document
from docx.shared import Inches
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from gui_bridge import JSApi
from homework_lms import Assignment
from homework_workflow import HomeworkWorkflow, _save, _task, _verified_files
import homework_workspace as ws


def png():
    out = io.BytesIO()
    Image.new("RGB", (12, 14), "blue").save(out, format="PNG")
    return out.getvalue()


def workbook(rows, *, shared="", prefix=""):
    out = io.BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr("xl/workbook.xml", """<workbook xmlns:r="urn:rels"><sheets>
            <sheet name="测量" r:id="r1"/><sheet name="隐藏" state="veryHidden" r:id="r2"/>
            <sheet name="外部" r:id="r3"/></sheets></workbook>""")
        z.writestr("xl/_rels/workbook.xml.rels", """<Relationships>
            <Relationship Id="r1" Type="urn:test/worksheet" Target="/xl/worksheets/sheet1.xml"/>
            <Relationship Id="r2" Type="urn:test/worksheet" Target="worksheets/sheet2.xml"/>
            <Relationship Id="r3" Type="urn:test/worksheet" Target="worksheets/sheet3.xml"
                          TargetMode="External"/></Relationships>""")
        z.writestr("xl/worksheets/sheet1.xml", prefix + """<worksheet xmlns="urn:sheet">
            <cols><col min="2" max="2" hidden="1"/></cols>
            <sheetData>""" + rows + "</sheetData></worksheet>")
        for index in (2, 3):
            z.writestr(f"xl/worksheets/sheet{index}.xml",
                       "<worksheet><sheetData><row><c><v>ignored</v></c></row></sheetData></worksheet>")
        z.writestr("xl/sharedStrings.xml", "<sst>" + shared + "</sst>")
        z.writestr("xl/vbaProject.bin", "ignored")
    return out.getvalue()


class StudentWorkspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "账号"
        self.folder = self.root / "10-20"
        self.folder.mkdir(parents=True)
        todo = Assignment(10, 20, "程序设计", "实验四", "homework", "2099-01-01T12:00:00Z", "编写程序")
        self.task = _task(todo, self.folder)
        self.task.update(status="ready", inputs={})
        self.source = self.base / "源代码"
        self.source.mkdir()
        self.code = self.source / "main.py"
        self.code.write_text("print(3)", encoding="utf-8")

    def add(self, kind, *paths):
        self.task = ws.apply(self.root, self.task, "import_files", ws.WorkspaceImport(kind, paths))

    def test_personal_copy_identity_images_and_remove(self):
        image = self.source / "结果.png"
        image.write_bytes(png())
        old = self.task["version"]
        self.add("personal", self.code, image)
        self.assertNotEqual(self.task["version"], old)
        self.assertNotIn(str(self.source), json.dumps(self.task["personal"], ensure_ascii=False))
        copies = ws.personal_paths(self.root, self.task)
        self.code.write_text("edited")
        self.assertEqual(copies[0].read_text(), "print(3)")
        self.assertTrue(self.task["has_images"])
        result = ws.preview(self.root, self.task, "personal", 1)
        self.assertTrue(result["image"].startswith("data:image/png;base64,"))
        self.task = ws.apply(self.root, self.task, "remove_personal", "1")
        self.assertEqual(ws.personal_paths(self.root, self.task), copies[:1])
        self.assertTrue(image.is_file())
        self.assertFalse(self.task["has_images"])
        with self.assertRaises(ValueError):
            ws.apply(self.root, self.task, "remove_personal", "-1")

    def test_local_writes_persist_under_task_version_without_lms(self):
        lms = Mock()
        flow = HomeworkWorkflow(lms, 12, self.base)
        folder = flow.root / self.task["id"]
        folder.mkdir()
        task_id, version = self.task["id"], self.task["version"]
        flow.state["tasks"][task_id] = dict(self.task, folder=str(folder))
        _save(flow.index, flow.state)
        flow.run("import_files", task_id, version, ws.WorkspaceImport("personal", (self.code,)))
        current = ws.current_task(flow, task_id, flow.read()["tasks"][task_id]["version"])
        self.assertEqual(ws.personal_paths(flow.root, current)[0].read_text(), "print(3)")
        with self.assertRaisesRegex(ValueError, "版本"):
            flow.run("remove_personal", task_id, version, "0")
        flow.run("import_files", task_id, current["version"], ws.WorkspaceImport("final", (self.code,)))
        final = HomeworkWorkflow(lms, 12, self.base).read()["tasks"][task_id]
        self.assertTrue(final["finalized"])
        self.assertEqual(_verified_files(folder, final), {"main.py": self.code.read_bytes()})
        self.assertFalse(lms.mock_calls)

    def test_project_paths_exclude_keys_hidden_build_and_links(self):
        for name in ("src", ".git", ".venv", "node_modules", "dist", "build"):
            (self.source / name).mkdir()
            (self.source / name / "util.py").write_bytes(b"pass")
        for name in ("cookie.json", "secret.txt", "bundle.exe", ".auth_state.json", "id_rsa.txt", ".env"):
            (self.source / name).write_bytes(b"x")
        (self.source / "unsafe.py").write_text("API_KEY = 'fictional-value'")
        (self.source / "linked.py").symlink_to(self.code)
        self.add("project", self.source)
        paths = ws.personal_paths(self.root, self.task)
        self.assertEqual({p.name for p in paths}, {"util.py", "main.py"})
        util = next(p for p in paths if p.name == "util.py")
        self.assertEqual(util.parent.name, "src")
        util.write_text("api_key = 'secret-in-edited-file'")
        with self.assertRaisesRegex(ValueError, "密钥"):
            ws.personal_paths(self.root, self.task)

    def test_personal_import_rejects_broken_batches_and_oversize(self):
        hidden = self.source / "credentials.json"
        hidden.write_text("{}")
        huge = self.source / "huge.txt"
        with huge.open("wb") as stream:
            stream.truncate(8 * 1024**2 + 1)
        link = self.source / "link.py"
        link.symlink_to(self.code)
        hard = self.source / "hard.txt"
        hard.hardlink_to(hidden)
        for path in (hidden, huge, link, hard):
            with self.subTest(name=path.name), self.assertRaises(ValueError):
                self.add("personal", self.code, path)
        self.assertFalse((self.folder / "个人材料").exists())
        with self.assertRaises(ValueError):
            ws.apply(self.root, self.task, "import_files", {"kind":"final", "paths":[str(self.code)]})

    def test_revise_and_finalize_exact_edited_bytes(self):
        data = self.source / "运行.csv"
        data.write_text("a,b")
        self.add("final", self.code, data)
        old = self.task
        installed = self.folder / old["files"][0]
        installed.write_bytes(b"print(42)")
        with self.assertRaises(ValueError):
            _verified_files(self.folder, old)
        self.assertEqual(ws.revision_paths(self.root, old, [0]), [installed])
        for wrong in ([False], [-1], [100], [0, 0], ["0"]):
            with self.assertRaises(ValueError):
                ws.revision_paths(self.root, old, wrong)
            with self.assertRaises(ValueError):
                ws.apply(self.root, old, "select_final", json.dumps(wrong))
        old.update(runs=[{"test":"previous"}])
        self.task = ws.apply(self.root, old, "select_final", "[0]")
        self.assertTrue(self.task["finalized"])
        self.assertEqual(self.task["status"], "generated")
        self.assertEqual(self.task["runs"], [])
        self.assertNotEqual(self.task["version"], old["version"])
        self.assertNotEqual(self.task["files"], old["files"][:1])
        self.assertEqual(_verified_files(self.folder, self.task), {"main.py": b"print(42)"})
        self.assertEqual(self.task["history"][0]["version"], old["version"])
        self.assertTrue((self.folder / old["files"][1]).is_file())
        installed.write_text("original changed again")
        self.assertEqual(_verified_files(self.folder, self.task), {"main.py": b"print(42)"})

    def test_final_rechecks_instructions_materials_and_permissions(self):
        self.task.update(requirements_text="必须提交 PDF")
        with self.assertRaisesRegex(ValueError, "格式"):
            self.add("final", self.code)
        self.task.update(requirements_text="")
        with self.assertRaisesRegex(ValueError, "重名"):
            self.add("final", self.code, self.code)
        material = self.folder / "资料" / "要求.txt"
        material.parent.mkdir()
        material.write_bytes(b"v1")
        name = str(material.relative_to(self.folder))
        self.task.update(materials=[name], inputs={name: sha256(b"v1").hexdigest()})
        material.write_bytes(b"v2")
        with self.assertRaisesRegex(ValueError, "同步"):
            self.add("final", self.code)
        for status in ("submitted", "uncertain", "inactive", "submitting"):
            self.task.update(status=status)
            with self.assertRaises(ValueError):
                self.add("final", self.code)
        self.assertFalse((self.folder / "交付").exists())

    def test_archive_does_not_accept_secrets(self):
        f = self.source / "作业.zip"
        for name, data in ((".env", b"foo"), ("token.txt", b"foo"), ("safe.py", b"password='dummy'"),
                           ("../traversal", b"x")):
            with ZipFile(f, "w") as z:
                z.writestr(name, data)
            with self.assertRaises(ValueError):
                self.add("final", f)
        with ZipFile(f, "w") as z:
            z.writestr("src/main.py", self.code.read_bytes())
        self.add("final", f)
        self.assertEqual(ws.preview(self.root, self.task, "files", 0)["text"], "src/main.py")

    def test_decoded_personal_documents_and_archives_are_checked_again_before_revision(self):
        document = Document()
        p = document.add_paragraph("API_")
        p.add_run("KEY=synthetic-value")
        word = io.BytesIO()
        document.save(word)
        files = {
            "报告.docx": word.getvalue(),
            "data.csv": "API_KEY=synthetic-value".encode("utf-16"),
            "readme.txt": b"API_\x01KEY=synthetic-value",
            "lab.ipynb": json.dumps({"cells": [{"cell_type": "code", "source": [
                "API_", "KEY=synthetic-value"]}]}).encode(),
        }
        for name, body in files.items():
            with self.subTest(name=name):
                source = self.source / name
                source.write_bytes(body)
                with self.assertRaisesRegex(ValueError, "密钥"):
                    self.add("personal", source)
                archive = self.source / "work.zip"
                with ZipFile(archive, "w") as z:
                    z.writestr("src/" + name, body)
                with self.assertRaisesRegex(ValueError, "密钥"):
                    self.add("final", archive)

        with ZipFile(archive, "w") as z:
            z.writestr("src/report.txt", "实验结果为 8".encode("utf-16"))
        self.add("final", archive)
        current, = ws.revision_paths(self.root, self.task, [0])
        with ZipFile(current, "w") as z:
            z.writestr("src/report.docx", word.getvalue())
        with self.assertRaisesRegex(ValueError, "密钥"):
            ws.revision_paths(self.root, self.task, [0])
        with self.assertRaisesRegex(ValueError, "密钥"):
            ws.apply(self.root, self.task, "select_final", "[0]")

    def test_pdf_text_is_checked_inside_archive(self):
        if sys.platform != "win32" and not shutil.which("pdftotext"):
            self.skipTest("需要 poppler-utils")
        pdf = self.source / "report.pdf"
        canvas = Canvas(str(pdf), pageCompression=1)
        canvas.drawString(30, 50, "API_KEY=synthetic-value")
        canvas.save()
        archive = self.source / "project.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("report.pdf", pdf.read_bytes())
        with self.assertRaisesRegex(ValueError, "密钥"):
            self.add("final", archive)

    def test_workbook_only_student_values_in_preview_and_context(self):
        source = self.source / "观测值.xlsx"
        source.write_bytes(workbook("""
            <row r="1">
              <c r="A1" t="s"><v>0</v></c><c r="B1"><v>ignored</v></c>
              <c r="C1" t="inlineStr"><is><t>电压</t></is></c>
            </row>
            <row r="2" hidden="true"><c r="A2"><v>ignored</v></c></row>
            <row r="3"><c r="A3"><v>2.75</v></c>
              <c r="C3"><f>ignored()</f><v>ignored-cache</v></c>
            </row>""", shared="<si><r><t>电</t></r><r><t>流</t></r></si><si><t>ignored</t></si>"))
        self.assertFalse(ws.materials.readable_courseware(source.name, source.stat().st_size))
        self.assertFalse(ws.materials.build_context([source], [source], "观测值")[0])
        self.add("personal", source)
        self.add("final", source)
        personal = ws.personal_paths(self.root, self.task)
        prior = ws.revision_paths(self.root, self.task, [0])
        for label, files in (("personal", personal), ("previous", prior)):
            included = set()
            context, warnings = ws.materials.build_context([], None, "", included=included, **{label:files})
            self.assertFalse(warnings)
            self.assertEqual(included, set(files))
            preview = ws.preview(self.root, self.task, "personal" if label == "personal" else "files", 0)
            for text in (context, preview["text"]):
                self.assertIn("工作表 · 测量", text)
                self.assertIn("A1=电流\tC1=电压", text)
                self.assertIn("A3=2.75", text)
                self.assertNotIn("ignored", text)
                self.assertNotIn("worksheets", text)
        altered = workbook('<row><c t="s"><v>0</v></c></row>',
                           shared="<si><r><t>API_</t></r><r><t>KEY=synthetic-value</t></r></si>")
        for path in personal + prior:
            path.write_bytes(altered)
        with self.assertRaisesRegex(ValueError, "密钥"):
            ws.personal_paths(self.root, self.task)
        with self.assertRaisesRegex(ValueError, "密钥"):
            ws.revision_paths(self.root, self.task, [0])

    def test_workbook_rejects_unsafe_empty_and_excessive_data(self):
        source = self.source / "数据.xlsx"
        row = "<row><c><v>12</v></c></row>"
        for data, reason in (
                (workbook(row, prefix="<!DOCTYPE worksheet>"), "DTD"),
                (workbook("<row><c><f>1+1</f><v>2</v></c></row>"), "可见"),
                (workbook("<row><c><v>API_KEY</v></c></row>"), "密钥"),
                (workbook("<row><c><v>" + "x" * 4097 + "</v></c></row>"), "过长"),
                (workbook("<row hidden='1'>" + "<c/>" * 50001 + "</row>"), "50000")):
            source.write_bytes(data)
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.add("personal", source)
        # A workbook outside the model budget may still be handed in unchanged.
        self.add("final", source)
        self.assertEqual(_verified_files(self.folder, self.task)[source.name], source.read_bytes())
        with self.assertRaisesRegex(ValueError, "50000"):
            ws.revision_paths(self.root, self.task, [0])

    def test_preview_rejects_arbitrary_paths_replaced_files_and_indices(self):
        self.add("personal", self.code)
        for group, index in (("other", 0), ("personal", -1), ("personal", True), ("personal", "0")):
            with self.assertRaises(ValueError):
                ws.preview(self.root, self.task, group, index)
        for bad in (str(self.code), "../main.py", "个人材料/../../main.py", "资料/main.py"):
            with self.assertRaises(ValueError):
                ws.preview(self.root, dict(self.task, personal=[bad]), "personal", 0)
        p = self.folder / self.task["personal"][0]
        p.unlink()
        p.symlink_to(self.code)
        for fn in (lambda:ws.preview(self.root, self.task, "personal", 0),
                   lambda:ws.personal_paths(self.root, self.task)):
            with self.assertRaises(ValueError):
                fn()

    def test_docx_inline_images_tables_and_no_html_rendering(self):
        word = self.source / "报告.docx"
        doc = Document()
        doc.add_paragraph("<script>not HTML</script>")
        doc.add_table(1, 1).cell(0, 0).text = "实验数据"
        doc.add_picture(io.BytesIO(png()), width=Inches(1))
        doc.save(word)
        self.add("personal", word)
        result = ws.preview(self.root, self.task, "personal", 0)
        self.assertEqual(result["kind"], "docx")
        text, table, image = result["blocks"]
        self.assertEqual(text["text"], "<script>not HTML</script>")
        self.assertEqual(table["rows"], [["实验数据"]])
        self.assertTrue(image["image"].startswith("data:image/png;base64,"))
        with ZipFile(word, "w") as z:
            z.writestr("word/document.xml", '<!DOCTYPE doc><doc><body/></doc>')
        with self.assertRaisesRegex(ValueError, "DTD"):
            ws._word(word.read_bytes())

    def test_pdf_preview_uses_page_numbers(self):
        if sys.platform != "win32" and not shutil.which("pdftotext"):
            self.skipTest("需要 poppler-utils")
        pdf = self.source / "报告.pdf"
        c = Canvas(str(pdf))
        for num in range(2):
            c.drawString(40, 100, str(num))
            c.showPage()
        c.save()
        self.add("personal", pdf)
        result = ws.preview(self.root, self.task, "personal", 0, 2)
        self.assertEqual((result["kind"], result["page"], result["pages"]), ("pdf", 2, 2))
        self.assertTrue(result["image"].startswith("data:image/png;base64,") or "1" in result["text"])
        if sys.platform == "win32":
            self.assertTrue(result["image"])
        elif importlib.util.find_spec("pypdfium2") is not None:
            count, image = ws._pdfium(pdf, 2)
            self.assertEqual(count, 2)
            self.assertTrue(image.startswith(b"\x89PNG"))
        with self.assertRaises(ValueError):
            ws.preview(self.root, self.task, "personal", 0, 3)

    def test_dialog_and_preview_bound_to_current_version_and_account(self):
        bridge = JSApi()
        window = bridge._window = Mock()
        service = bridge._homework = Mock()
        service.workflow.root = self.root
        service.workflow.read.return_value = {"tasks":{self.task["id"]:self.task}}
        task, version = self.task["id"], self.task["version"]
        self.assertFalse(bridge.homework_action("import_files", task, version, str(self.code))["success"])
        self.assertFalse(bridge.homework_import(task, "stale", "personal")["success"])
        window.create_file_dialog.assert_not_called()
        window.create_file_dialog.return_value = None
        self.assertTrue(bridge.homework_import(task, version, "personal")["cancelled"])
        service.action.return_value = {"success":True}
        window.create_file_dialog.return_value = (str(self.code),)
        self.assertTrue(bridge.homework_import(task, version, "personal")["success"])
        service.action.assert_called_once_with("import_files", task, version,
                                               ws.WorkspaceImport("personal", (self.code,)))
        self.add("personal", self.code)
        service.workflow.read.return_value = {"tasks":{task:self.task}}
        self.assertFalse(bridge.homework_preview(task, version, "personal", 0)["success"])
        response = bridge.homework_preview(task, self.task["version"], "personal", 0)
        self.assertEqual(response["text"], "print(3)")
        def switch(*args, **kwargs):
            bridge._homework = None
            return [str(self.code)]
        window.create_file_dialog.side_effect = switch
        self.assertFalse(bridge.homework_import(task, self.task["version"], "personal")["success"])
        self.assertEqual(service.action.call_count, 1)
