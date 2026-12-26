"""Use only synthetic images and a local OCR double. No provider sessions."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from PIL.PngImagePlugin import PngInfo

import homework_vision as vision


def png():
    result = io.BytesIO()
    tag = PngInfo()
    tag.add_text("Title", "hidden")
    pixels = Image.new("RGBA", (4, 8), (1, 2, 3, 0))
    pixels.putpixel((1, 1), (120, 90, 11, 255))
    pixels.save(result, "PNG", pnginfo=tag)
    return result.getvalue() + b"hidden"


class VisionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.pic = self.root / "示意图.png"
        self.pic.write_bytes(png())
        env = patch.dict(os.environ, {"CHANGKE_AI_KEY": "not-real"}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_account_settings_override_environment(self):
        self.assertEqual(vision.mode("gemini"), "text")
        self.assertEqual(vision.mode("codex"), "native")
        with patch.object(vision, "_tesseract", return_value="tesseract"):
            os.environ.update(CHANGKE_GEMINI_VISION="1", CHANGKE_AI_VISION="1", CHANGKE_OCR="1")
            for provider in ("api", "gemini"):
                self.assertEqual(vision.mode(provider), "native")
                self.assertEqual(vision.mode(provider, native=False), "ocr")
                self.assertEqual(vision.mode(provider, native=False, ocr=False), "text")
            self.assertEqual(vision.mode("deepseek", native=True), "ocr")
            self.assertEqual(vision.mode("deepseek", native=True, ocr=False), "text")
        with patch.object(vision, "_tesseract", return_value=None):
            self.assertEqual(vision.mode("deepseek", ocr=True), "text")

    def test_only_requested_files_and_no_metadata(self):
        wrong = self.root / "another.jpg"
        wrong.write_bytes(b"not a picture")
        result = vision.prepare("api", [self.pic, self.pic, self.root / "other.txt"], native=True)
        images, text, covered = result
        self.assertEqual(covered, {self.pic})
        self.assertIn(self.pic.name, text)
        self.assertNotIn(str(self.root), text)
        self.assertEqual(len(images), 1)
        self.assertNotIn(b"hidden", images[0])
        with Image.open(io.BytesIO(images[0])) as img:
            self.assertEqual(img.getpixel((0, 0)), (255, 255, 255))
            self.assertEqual(img.getpixel((1, 1)), (120, 90, 11))
        self.assertEqual(vision.prepare("gemini", [wrong], native=True, transcribed=True), ((), "", set()))
        for engine in ("api", "gemini", "deepseek"):
            with self.assertRaisesRegex(ValueError, "转录"):
                vision.prepare(engine, [self.pic])
        with self.assertRaises(ValueError):
            vision.prepare("gemini", [self.pic, wrong], native=True)

    def test_api_keeps_text_contract_and_uses_inline_data_only(self):
        task = {"test": "题目"}
        self.assertEqual(json.loads(vision.api_content(task)), task)
        body = vision.api_content(task, [png()])
        self.assertEqual(json.loads(body[0]["text"]), task)
        self.assertEqual(body[1]["type"], "image_url")
        prefix, payload = body[1]["image_url"]["url"].split(",")
        self.assertEqual(prefix, "data:image/png;base64")
        self.assertEqual(base64.b64decode(payload), vision.checked_images([png()])[0])
        for bad in ([png()] * 9, ["https://example.org/a.png"], [b"abc"]):
            with self.assertRaises(ValueError):
                vision.api_content(task, bad)

    def test_codex_stages_only_converted_pages_and_original_png_once(self):
        import homework_codex_files as exchange
        pdf = self.root / "scan.pdf"
        pdf.write_bytes(b"%PDF")
        page = "data:image/png;base64," + base64.b64encode(png()).decode()
        with patch("homework_workspace._pdf", return_value=dict(pages=2, image=page)):
            images, text, covered = vision.prepare("codex", [pdf, self.pic], scanned=[pdf])
        self.assertEqual(covered, {pdf})
        work = self.root / "workspace"
        work.mkdir()
        staged = []
        exchange.prepare(work.resolve(), title="图像", course="课程", description="",
                         context=text, materials=[pdf, self.pic], feedback="", images=images,
                         staged_inputs=staged)
        self.assertEqual(len(staged), 3)
        self.assertEqual([s["relative"] for s in staged[:2]], ["图 1", "图 2"])
        for row in staged:
            self.assertTrue((work / row["path"]).read_bytes().startswith(b"\x89PNG"))

    def test_scans_all_pages_or_stops(self):
        pdf = self.root / "scan.pdf"
        pdf.write_bytes(b"%PDF")
        page = "data:image/png;base64," + base64.b64encode(png()).decode()
        with patch("homework_workspace._pdf", return_value=dict(pages=2, image=page)) as render:
            self.assertEqual(vision.prepare("api", [pdf], native=True), ((), "", set()))
            images, text, covered = vision.prepare("api", [pdf], native=True, scanned=[pdf])
            self.assertEqual(covered, {pdf})
            self.assertEqual(len(images), 2)
            self.assertIn("第 2 页", text)
            self.assertEqual([args.args[1] for args in render.call_args_list], [1, 2])
            for bad in (dict(pages=1, text="partial"), dict(pages=9, image=page)):
                render.return_value = bad
                with self.assertRaises(ValueError):
                    vision.prepare("gemini", [pdf], native=True, scanned=[pdf])
        with self.assertRaises(ValueError):
            path = self.root / "files.zip"
            vision.prepare("api", [path], native=True, scanned=[path])

    def test_ocr_uses_sanitized_pixels_temporary_environment_and_no_keys(self):
        outputs = ["实验 A\n数值 12", "api_key=secret", "", "x" * 65537]
        working = []

        def local(args, **kwargs):
            self.assertEqual(args[1:], ["stdin", "stdout", "-l", "chi_sim+eng"])
            self.assertFalse(kwargs.get("shell"))
            self.assertNotIn("CHANGKE_AI_KEY", kwargs["env"])
            self.assertNotIn(b"hidden", kwargs["input"])
            working.append(Path(kwargs["cwd"]))
            kwargs["stdout"].write(outputs.pop(0).encode())
            return subprocess.CompletedProcess(args, 0)

        with patch.object(vision, "_tesseract", return_value="tesseract"), \
                patch.object(subprocess, "run", side_effect=local) as run:
            images, text, covered = vision.prepare("deepseek", [self.pic], native=True, ocr=True)
            self.assertEqual(images, ())
            self.assertIn("数值 12", text)
            self.assertEqual(covered, {self.pic})
            for _ in range(3):
                with self.assertRaises(ValueError):
                    vision.prepare("deepseek", [self.pic], ocr=True)
            run.side_effect = subprocess.TimeoutExpired("tesseract", 20)
            with self.assertRaisesRegex(ValueError, "超时"):
                vision.prepare("deepseek", [self.pic], ocr=True)
            os.environ["CHANGKE_OCR_LANG"] = "../lang"
            with self.assertRaisesRegex(ValueError, "语言"):
                vision.prepare("deepseek", [self.pic], ocr=True)
            self.assertEqual(run.call_count, 5)
        self.assertTrue(all(not path.exists() for path in working))

    def test_ocr_rejects_partial_language_load_even_on_exit_zero(self):
        def partial(args, **kwargs):
            kwargs["stderr"].write(b"Failed loading language 'chi_sim'\n")
            kwargs["stdout"].write(b"partial English text")
            return subprocess.CompletedProcess(args, 0)

        with patch.object(vision, "_tesseract", return_value="tesseract"), \
                patch.object(subprocess, "run", side_effect=partial):
            with self.assertRaisesRegex(ValueError, "语言包"):
                vision.prepare("deepseek", [self.pic], ocr=True)

    def test_symlinked_image_is_rejected(self):
        link = self.root / "alias.png"
        try:
            link.symlink_to(self.pic)
        except OSError:
            self.skipTest("symlinks not available")
        with self.assertRaises(ValueError):
            vision.prepare("gemini", [link], native=True)
