"""Offline checks for strict, complete data staging into experiment containers."""
from pathlib import Path
import io
import csv
import tempfile
import unittest
from zipfile import ZipFile

from PIL import Image

from homework_lab import prepare_inputs


def workbook(row, second=False):
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns:r="urn:relationship"><sheets>'
                   '<sheet r:id="r1" name="测量"/><sheet r:id="r2" name="备注" state="hidden"/>'
                   + ('<sheet r:id="r3" name="计算"/>' if second else '') + '</sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships>' + ''.join(
            f'<Relationship Type="urn:test/worksheet" Id="r{i}" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, 4)) + '</Relationships>')
        for i, values in enumerate((row, "<row><c><v>hidden</v></c></row>",
                                    "<row><c><v>123</v></c></row>"), 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml",
                       '<worksheet><cols><col min="2" max="2" hidden="1"/></cols>'
                       '<sheetData>' + values + '</sheetData></worksheet>')
    return stream.getvalue()


class InputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def put(self, name, data=b"data"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_text_instructions_and_code_not_counted_as_missing_data(self):
        names = [f"说明书{i}.txt" for i in range(20)] + ["实验指导书.docx", "main.py", "README.txt"]
        files, names, issues = prepare_inputs([self.put(n) for n in names] + [self.put("data.txt")])
        self.assertEqual(files, {"data.txt": b"data"})
        self.assertEqual(names, {"data.txt": "作业附件 · data.txt"})
        self.assertFalse(issues)

    def test_duplicate_inside_zip_and_across_direct_inputs_keep_distinct_sources(self):
        source = self.put("示例.zip")
        with ZipFile(source, "w") as z:
            z.writestr("train/data.csv", b"train")
            z.writestr("test/Data.csv", b"test")
        local = self.put(Path("个人材料") / ("1"*32) / "工程" / "data.csv")
        files, names, issues = prepare_inputs([source, local, self.put("input-01.csv", b"reserved")])
        self.assertFalse(issues)
        self.assertEqual(len(files), 4)
        self.assertEqual(files["input-01.csv"], b"reserved")
        self.assertNotIn("data.csv", files)
        self.assertEqual(names.keys(), files.keys())
        self.assertEqual({files[k]:v for k,v in names.items()}[b"train"], "作业附件 · 示例.zip/train/data.csv")
        self.assertEqual({files[k]:v for k,v in names.items()}[b"data"], "个人材料 · 工程/data.csv")

    def test_atomic_failure_on_corruption_hidden_or_oversized_data(self):
        sample = self.put("good.csv", b"x,y")
        link = self.root / "link.csv"
        link.symlink_to(sample)
        invalid = [link, self.put(".secret.txt"), self.put("data.mat"), self.put("empty.tsv", b""),
                   self.put("broken.zip"), self.put("file.csv", b"12345")]
        for i, path in enumerate(("../evil.csv", ".secret/observed.csv", "records.xlsx", "data.zip")):
            archive = self.put(f"{i}.zip")
            with ZipFile(archive, "w") as z:
                z.writestr(path, "x")
            invalid.append(archive)
        for bad in invalid:
            with self.subTest(bad=bad.name):
                files, names, issues = prepare_inputs([sample, bad], limit=7)
                self.assertTrue(issues)
                self.assertEqual((files, names), ({}, {}))
        self.assertTrue(prepare_inputs([self.put(str(i)+".csv") for i in range(17)])[2])

    def test_filtered_image_contains_pixels_but_no_metadata_or_appended_payload(self):
        source = io.BytesIO()
        Image.new("RGB", (4, 3), "red").save(source, "PNG")
        path = self.put("screenshot.png", source.getvalue() + b"private")
        files, _, issues = prepare_inputs([path])
        self.assertFalse(issues)
        self.assertNotIn(b"private", files[path.name])
        with Image.open(io.BytesIO(files[path.name])) as image:
            self.assertEqual(image.size, (4, 3))
        self.assertTrue(prepare_inputs([self.put("invalid.png", b"not an image")])[2])

    def test_workbook_visible_csv_and_source_mapping(self):
        raw = workbook("""
            <row r="1">
              <c r="A1" t="inlineStr"><is><t>设备,编号</t></is></c>
              <c r="B1"><v>hidden-column</v></c>
              <c r="C1"><v>电压</v></c>
            </row>
            <row r="2" hidden="1"><c r="A2"><v>hidden-row</v></c></row>
            <row r="3"><c r="A3"><v>12</v></c><c r="C3"><f>SUM(A3)</f><v>cache</v></c></row>
            <row r="4"><c r="A4"><v>13</v></c><c r="C4"><v>3.14</v></c></row>
        """, second=True)
        source = self.put(Path("个人材料") / ("a"*32) / "实验数据.xlsx", raw)
        files, names, issues = prepare_inputs([source])
        self.assertFalse(issues)
        self.assertEqual(list(files), ["实验数据-sheet-1.csv", "实验数据-sheet-2.csv"])
        self.assertEqual(list(csv.reader(io.StringIO(files["实验数据-sheet-1.csv"].decode()))),
                         [["设备,编号","电压"],["12",""],["13","3.14"]])
        self.assertEqual(files["实验数据-sheet-2.csv"], b"123\r\n")
        self.assertIn("个人材料 · 实验数据.xlsx · 工作表 测量", names["实验数据-sheet-1.csv"])
        archive = self.put(Path("交付") / "draft" / "files.zip")
        with ZipFile(archive, "w") as z:
            z.writestr("demo/实验数据.xlsx", raw)
        self.assertEqual(prepare_inputs([archive])[0], files)
        self.assertEqual(raw, source.read_bytes())
        self.assertTrue(prepare_inputs([self.put("bad.xlsx", workbook('<row><c><f>1</f><v>1</v></c></row>'))])[2])
