import io
import stat
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from homework_materials import archive_data, build_context


class MaterialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_related_slides_and_word_table(self):
        task = self.root / "要求.docx"
        with ZipFile(task, "w") as z:
            z.writestr("word/document.xml", """
            <w:document xmlns:w="urn:word"><w:tbl><w:tr><w:tc>
            <w:p><w:r><w:t>学生</w:t><w:t>姓名</w:t><w:tab/><w:t>学号</w:t></w:r></w:p>
            <w:p><w:r><w:t>写出分析</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:document>""")
        course = self.root / "课件"
        course.mkdir()
        with ZipFile(course / "数据分析.pptx", "w") as z:
            for i in (10, 2):
                z.writestr(f"ppt/slides/slide{i}.xml",
                           f'<a:p xmlns:a="urn:slide"><a:t>第{i}页</a:t></a:p>')
        (course / "课程介绍.txt").write_text("无关内容", encoding="utf-8")
        text, warnings = build_context([task], course, "实验4 数据分析实验")
        self.assertFalse(warnings)
        self.assertIn("学生姓名\t学号\n写出分析", text)
        self.assertIn("数据分析.pptx", text)
        self.assertLess(text.index("写出分析"), text.index("第2页"))
        self.assertLess(text.index("第2页"), text.index("第10页"))
        self.assertNotIn("无关内容", text)

    def test_inline_image_warns_that_text_excludes_image(self):
        image = self.root / "正文图片_123.png"
        image.touch()
        context, notes = build_context([image], [], "课程评分标准")
        self.assertEqual(context, "")
        self.assertIn(image.name, notes[0])
        self.assertIn("未转成文字", notes[0])

    def test_explicit_courseware_snapshot_ignores_stale_siblings(self):
        chapter = self.root / "卷积模型"
        chapter.mkdir()
        current = chapter / "讲义.txt"
        current.write_text("本次同步", encoding="utf-8")
        (chapter / "卷积模型旧版.txt").write_text("旧讲义", encoding="utf-8")
        text, warnings = build_context([], [current], "实验三 卷积模型")
        self.assertFalse(warnings)
        self.assertIn("本次同步", text)
        self.assertNotIn("旧讲义", text)
        self.assertNotIn(str(self.root), text)
        self.assertEqual(build_context([], [], "实验三 卷积模型"), ("", []))

    def test_word97_piece_table(self):
        # Two noncontiguous text fragments, followed by a non-body story.
        task = self.root / "模板.doc"
        task.touch()
        doc = bytearray(1024)
        doc[:2] = b"\xec\xa5"
        struct.pack_into("<I", doc, 76, 5)
        doc[600:604] = "题目".encode("utf-16le")
        doc[800:808] = "：算法尾".encode("utf-16le")
        piece_table = struct.pack("<III", 0, 2, 6)
        piece_table += b"".join(struct.pack("<HIH", 0, pos, 0) for pos in (600, 800))
        table = struct.pack("<BI", 2, len(piece_table)) + piece_table
        struct.pack_into("<II", doc, 0x1A2, 0, len(table))
        with patch("olefile.OleFileIO") as ole:
            ole.return_value.__enter__.return_value.openstream.side_effect = [
                io.BytesIO(doc), io.BytesIO(table)]
            text, warnings = build_context([task], None, "")
        self.assertFalse(warnings)
        self.assertIn("题目：算法", text)
        self.assertNotIn("尾", text)

    def test_zip_only_safe_bounded_sources(self):
        archive = self.root / "附件.zip"
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as z:
            z.writestr("project/main.py", "raise AssertionError('源码只能当作正文')")
            z.writestr("说明.txt", "提交要求".encode("gb18030"))
            z.writestr("../outside.txt", "不应读取")
            z.writestr("sub\\..\\bad.txt", "不应读取")
            z.writestr("C:/bad.txt", "不应读取")
            z.writestr("tool.exe", "不应读取")
            z.writestr("large.txt", b"X" * 2_000_000)
            link = ZipInfo("link.txt")
            link.external_attr = stat.S_IFLNK << 16
            z.writestr(link, "不应读取")
        text, warnings = build_context([archive], None, "")
        self.assertIn("附件.zip/project/main.py", text)
        self.assertIn("源码只能当作正文", text)
        self.assertIn("提交要求", text)
        self.assertNotIn("不应读取", text)
        self.assertNotIn("large.txt", text)
        self.assertFalse((self.root / "outside.txt").exists())
        self.assertTrue(warnings)

    def test_bad_file_does_not_hide_other_materials(self):
        task = self.root / "实验.docx"
        with ZipFile(task, "w") as z:
            z.writestr("word/document.xml",
                       '<!DOCTYPE doc [<!ENTITY ref "外部内容">]><p><t>&ref;</t></p>')
        data = self.root / "数据.txt"
        data.write_text("真实输入", encoding="utf-8")
        pdf = self.root / "报告.pdf"
        pdf.touch()
        with patch("homework_materials.shutil.which", return_value=None):
            text, warnings = build_context([task, pdf, data], None, "")
        self.assertNotIn("外部内容", text)
        self.assertIn("真实输入", text)
        self.assertIn("pdftotext", "\n".join(warnings))
        self.assertIn("DTD", "\n".join(warnings))

    def test_lab_data_is_flat_unique_and_limited(self):
        archive = self.root / "dataset.zip"
        with ZipFile(archive, "w") as z:
            z.writestr("train/同名.csv", "training")
            z.writestr("test/同名.csv", "test")
            z.writestr("test/.hidden.csv", "hidden")
            z.writestr(".hidden/data.csv", "hidden")
            z.writestr("../outside.csv", "invalid")
            z.writestr("run.py", "raise AssertionError")
            for i in range(20):
                z.writestr(f"train/{i}.CSV", "123")
        self.assertEqual(archive_data(archive, {".csv"}, 5), {"0.CSV": b"123"})
        self.assertEqual(len(archive_data(archive, {".csv"}, 1000)), 16)
        archive.write_bytes(b"bad input")
        self.assertEqual(archive_data(archive, {".csv"}, 1000), {})

    def test_context_budget_preserves_source_and_tail(self):
        task = self.root / "任务.txt"
        task.write_text("要求说明" + "x" * 5000 + "提交为 PDF", encoding="utf-8")
        code = self.root / "main.java"
        code.write_text("public class Example {}", encoding="utf-8")
        text, warnings = build_context([task, code], None, "", max_chars=150)
        self.assertTrue(warnings)
        self.assertLessEqual(len(text), 150)
        self.assertIn("要求说明", text)
        self.assertIn("提交为 PDF", text)
        self.assertIn("public class Example", text)
        self.assertEqual(build_context([task], None, "", max_chars=4)[0], "")

    def test_rar_uses_only_print_and_list_commands(self):
        task = self.root / "材料.rar"
        task.touch()
        with patch("homework_materials._run", side_effect=[
            b"../outside.txt\n@list.txt\nREADME.md\n", b"read only"
        ]) as invoke:
            text, warnings = build_context([task], None, "")
        self.assertIn("read only", text)
        self.assertTrue(warnings)
        self.assertEqual([c.args[0][1] for c in invoke.call_args_list], ["lb", "p"])
        self.assertEqual(invoke.call_args.args[0][-1], "README.md")


if __name__ == "__main__":
    unittest.main()
