"""Offline boundary tests for applying student annotations to delivery copies."""
import codecs
import io
import stat
import unittest
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from PIL import Image

import homework_revision_doc as doc


def word(document):
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def package(*items):
    stream = io.BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as z:
        z.comment = b"report"
        for name, content in items:
            z.writestr(name, content)
    return stream.getvalue()


def change(text, quote, replacement):
    start = text.rindex(quote)
    return dict(start=start, end=start + len(quote), quote=quote, replacement=replacement)


class RevisionDocument(unittest.TestCase):
    def test_word_multiple_ranges_repeated_quotes_runs_table_and_media(self):
        d = Document()
        d.sections[0].header.paragraphs[0].text = "页眉里的原文"
        d.add_heading("实验报告", level=1)
        p = d.add_paragraph("🧪原文。")
        p.add_run("第二段原").bold = True
        p.add_run("文不删除。").italic = True
        pic = io.BytesIO()
        Image.new("RGB", (3, 3), "green").save(pic, format="PNG")
        d.add_picture(pic)
        table = d.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "结论"
        table.cell(0, 1).text = "一二三四"
        data = word(d)
        text = doc.read("报告.docx", data)
        self.assertEqual(text, "实验报告\n🧪原文。第二段原文不删除。\n\n结论\n一二三四")
        edits = [change(text, "原文", " <改&后> "), change(text, "二", ""),
                 change(text, "三", "下一个"), change(text, "不删除", "保留")]
        doc.validate_selection("报告.docx", data, [{k: e[k] for k in ("start", "end", "quote")} for e in edits])
        result = doc.patch("报告.docx", data, edits)
        actual = Document(io.BytesIO(result))
        self.assertEqual(actual.paragraphs[1].text, "🧪原文。第二段 <改&后> 保留。")
        self.assertTrue(actual.paragraphs[1].runs[1].bold)
        self.assertTrue(actual.paragraphs[1].runs[2].italic)
        self.assertEqual(actual.tables[0].cell(0, 1).text, "一下一个四")
        self.assertEqual(len(actual.inline_shapes), 1)
        with ZipFile(io.BytesIO(result)) as updated, ZipFile(io.BytesIO(data)) as original:
            self.assertEqual(updated.namelist(), original.namelist())
            for name in updated.namelist():
                if name != "word/document.xml":
                    self.assertEqual(updated.read(name), original.read(name))

    def test_markdown_and_plain_text_keep_mixed_newlines_and_encodings(self):
        content = "# 标题\r\n这里是标题\r保留\n"
        for bom, encoding in [(b"", "utf-8"), (codecs.BOM_UTF8, "utf-8"), (b"", "gb18030"),
                              (codecs.BOM_UTF16_BE, "utf-16-be"), (codecs.BOM_UTF16_LE, "utf-16-le")]:
            with self.subTest(encoding=encoding):
                data = bom + content.encode(encoding)
                text = doc.read("报告.MD", data)
                self.assertEqual(text, "# 标题\n这里是标题\n保留\n")
                edits = [change(text, "标题", "结论"), change(text, "这里是", "")]
                updated = doc.patch("报告.MD", data, edits)
                self.assertEqual(updated, bom + "# 标题\r\n结论\r保留\n".encode(encoding))

    def test_unchanged_quote_preserves_runs_and_unselected_breaks(self):
        d = Document()
        p = d.add_paragraph("上标")
        p.add_run("2").font.superscript = True
        p.add_run("\t后文\n结束")
        data = word(d)
        text = doc.read("文档.docx", data)
        self.assertEqual(text, "上标2\t后文\n结束")
        with self.assertRaises(ValueError):
            doc.validate_selection("文档.docx", data, [change(text, "2\t后文", "合并")])
        result = doc.patch("文档.docx", data, [change(text, "上标2", "上标2"), change(text, "后文", "改")])
        p = Document(io.BytesIO(result)).paragraphs[0]
        self.assertEqual(p.text, "上标2\t改\n结束")
        self.assertEqual(p.runs[1].text, "2")
        self.assertTrue(p.runs[1].font.superscript)

    def test_stale_malformed_overlaps_and_cross_paragraph_fail_before_call(self):
        d = Document()
        d.add_paragraph("一二三")
        d.add_paragraph("四")
        data = word(d)
        text = doc.read("文档.docx", data)
        first = change(text, "一二", "替换")
        for edits in [[], [dict(first, start=False)], [dict(first, quote="二三")],
                      [first, change(text, "二三", "不可重叠")], [change(text, "三\n四", "跨段")],
                      [dict(first, end=500)], [dict(first, start=-1)], [first] * 33]:
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                doc.validate_selection("文档.docx", data, edits)
        for replacement in [None, "\0", "换\n行", "\ud800", "教师评语：优秀"]:
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                doc.patch("文档.docx", data, [dict(first, replacement=replacement)])
        with self.assertRaises(ValueError):
            doc.patch("txt.txt", b"report", [change("report", "report", "")])

    def test_linked_word_and_reserved_fields(self):
        d = Document()
        d.add_paragraph("老师评语：")
        table = d.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "说明"
        table.cell(0, 1).text = "教师签字"
        table.cell(1, 1).text = "保留"
        data = word(d)
        text = doc.read("表.docx", data)
        for quote in ("老师", "签字", "保留"):
            with self.assertRaises(ValueError):
                doc.validate_selection("表.docx", data, [change(text, quote, "改")])
        doc.validate_selection("表.docx", data, [change(text, "说明", "学生说明")])
        d.part.relate_to("https://example.org/", RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
        with self.assertRaises(ValueError):
            doc.read("文档.docx", word(d))

    def test_selected_zip_member_only_and_pdf_round_trip(self):
        data = package(("a/", b""), ("a/报告.md", "旧"), ("b/报告.md", "旧"), ("程序.py", "pass"),
                       ("报告.pdf", b"%PDF-1.4"), ("另一个.zip", package(("内容.txt", "未读取"))))
        self.assertEqual(set(doc.reports(data)), {"a/报告.md", "b/报告.md", "报告.pdf"})
        updates = {"a/报告.md": "新".encode(), "报告.pdf": b"%PDF-1.5"}
        result = doc.patch_zip(data, updates)
        with ZipFile(io.BytesIO(result)) as updated, ZipFile(io.BytesIO(data)) as original:
            self.assertEqual(updated.comment, original.comment)
            self.assertEqual(updated.namelist(), original.namelist())
            for name in original.namelist():
                self.assertEqual(updated.read(name), updates.get(name, original.read(name)))
        for bad in [{"无.txt": b"bad"}, {"程序.py": b"bad"}, {"报告.pdf": b"bad"}]:
            with self.assertRaises(ValueError):
                doc.patch_zip(data, bad)

    def test_reject_unsafe_or_malformed_package(self):
        link = ZipInfo("link.txt")
        link.external_attr = stat.S_IFLNK << 16
        for bad in [b"not zip", package((link, "outside")), package(("../outside.txt", "bad")),
                    package(("C:/bad.txt", "bad")), package(("a.txt", "1"), ("A.txt", "2")),
                    package(("abc.txt", "file"), ("abc.txt/report.docx", "bad")),
                    package(("huge.txt", b"0" * 2_000_000))]:
            with self.assertRaises(ValueError):
                doc.reports(bad)
        with self.assertRaises(ValueError):
            doc.read("报告.docx", package(("word/document.xml", '<!DOCTYPE x><x/>')))
        with self.assertRaises(ValueError):
            doc.read("报告.txt", b"x" * 120001)


if __name__ == "__main__":
    unittest.main()
