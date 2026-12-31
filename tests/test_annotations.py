"""Exercise the desktop RPC boundary and real version writes without an LMS session."""
import io
from hashlib import sha256
import json
import os
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from docx import Document
import requests

from gui_bridge import JSApi
import homework_ai
import homework_jobs
from homework_lms import Assignment
from homework_service import HomeworkService
from homework_workflow import _task, _verified_files, _save
import homework_usage


def comment(text, quote, note, *, last=False):
    start = (text.rindex if last else text.index)(quote)
    return dict(start=start, end=start + len(quote), quote=quote, note=note)


def payload(doc, comments):
    return json.dumps(dict(index=doc["index"], member=doc["member"], digest=doc["digest"],
                           comments=comments), ensure_ascii=False)


def reply(*texts):
    return json.dumps({"edits": [dict(id=i, replacement=s) for i, s in enumerate(texts, 1)][::-1]})


def word():
    doc = Document()
    doc.add_paragraph("这一段不发送给 AI。")
    p = doc.add_paragraph("🧪 现象很好。第二组现象")
    p.add_run("很好").bold = True
    p.add_run("。")
    doc.add_paragraph("总量 = 70 kWh。")
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


def archive(**files):
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        for name, value in files.items():
            z.writestr(name, value)
    return stream.getvalue()


class Annotations(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.lms = Mock()
        self.lms.account.return_value = 42
        self.task = Assignment(2, 9, "数据", "分析", "homework", "", "课程要求不会进入批注请求")
        self.lms.todos.return_value = [self.task]
        self.lms.detail.return_value = self.task
        for p in (patch.dict(os.environ, {"CHANGKE_AI_BASE_URL": "https://example.org/v1",
                                         "CHANGKE_AI_MODEL": "local", "CHANGKE_AI_KEY": ""}),
                  patch("homework_service.HomeworkLMS", return_value=self.lms),
                  patch("homework_service.HomeworkService._detect", return_value=(True, "", [], "")),
                  patch("homework_gemini.detect", return_value=(True, "")),
                  patch("homework_antigravity.detect", return_value=(True, "")),
                  patch("requests.Session.send", side_effect=AssertionError("unexpected network access")),
                  patch("homework_workflow.LiveSubmission", side_effect=AssertionError("unexpected submission"))):
            p.start()
            self.addCleanup(p.stop)
        self.api = JSApi()
        self.api._homework = self.service = HomeworkService(None, 42, directory=self.base)
        self.addCleanup(self.service.close)
        self.flow = self.service.workflow
        self.folder = self.flow.root / self.task.id
        self.path = self.folder / "交付" / "old"
        self.path.mkdir(parents=True)
        self.version = "initial"
        self.key = self.task.id, self.version

    def install(self, files, **extra):
        for name, data in files.items():
            (self.path / name).write_bytes(data)
        task = _task(self.task, self.folder)
        task.update(version=self.version, files=[str((self.path / k).relative_to(self.folder)) for k in files],
                    hashes={k: sha256(v).hexdigest() for k, v in files.items()}, status="generated",
                    inputs={}, finalized=True, preview="不可靠的摘要", skill="old",
                    model="old model", engine="codex")
        task.update(extra)
        self.flow.state.update(engine="api", api_model="first", api_effort="medium", tasks={self.task.id: task})
        _save(self.flow.index, self.flow.state)
        return task

    def document(self, index=-1, member=""):
        doc = self.api.homework_annotation_document(*self.key, index, member)
        self.assertTrue(doc["success"], doc)
        return doc

    def saved(self):
        return self.flow.read()["tasks"][self.task.id]

    def test_docx_two_comments_one_request_partial_accept_zip_mirror_history(self):
        settings = self.api.homework_skills()
        saved = self.api.homework_skill_change(settings["revision"], "prompt", {"prompt": "总提示词不进入批注"})
        self.assertTrue(saved["success"])
        before = word()
        script = b"print(70)"
        z = archive(**{"src/main.py": script, "result/分析.docx": before})
        self.install({"分析.docx": before, "results.zip": z, "main.py": script},
                     ai_override=dict(engine="api", model="second", effort="high"))
        doc = self.document()
        self.assertEqual(doc["name"], "分析.docx")
        text = doc["text"]
        comments = [comment(text, "现象很好", "避免主观评价", last=True),
                    comment(text, "总量", "在前面加用电")]
        wire = requests.Response()
        wire.status_code = 200
        answer = reply("读数未见异常", "用电总量")
        wire._content = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": answer}}],
                                    "usage": {"prompt_tokens": 42, "completion_tokens": 28}}).encode()
        with patch("requests.Session.send", return_value=wire) as send, \
                patch("homework_ai.for_stage", side_effect=AssertionError), \
                patch("homework_ai.generate", side_effect=AssertionError):
            res = self.api.homework_suggest(*self.key, payload(doc, comments))
        self.assertTrue(res["success"], res)
        send.assert_called_once()
        body = json.loads(send.call_args.args[0].body)
        self.assertNotIn("总提示词不进入批注", str(body))
        self.assertNotIn("高分实验报告撰写与排版", str(body))
        self.assertEqual((body["model"], body["reasoning_effort"]), ("second", "high"))
        request = json.loads(body["messages"][1]["content"])
        self.assertEqual(len(request["comments"]), 2)
        self.assertNotIn("这一段", str(request))
        self.assertNotIn("课程要求", str(request))
        self.assertNotIn("main.py", str(request))
        self.assertNotIn("避免主观评价", self.flow.index.read_text(encoding="utf-8"))
        self.assertEqual(self.saved()["version"], self.version)
        self.assertEqual(res["edits"][0], dict(id=1, replacement="读数未见异常"))
        self.assertEqual(homework_usage.summary(self.flow.root, self.task.id)["models"][0]["calls"], 1)
        accepted = self.api.homework_accept_annotations(*self.key, res["token"], [1])
        self.assertTrue(accepted["success"], accepted)
        task = self.saved()
        self.assertNotEqual(task["version"], self.version)
        self.assertEqual(task["history"][0]["version"], self.version)
        self.assertEqual(task["skill"], "")
        self.assertEqual(task["model"], "second · high")
        self.assertFalse(task["finalized"])
        files = _verified_files(self.folder, task)
        self.assertEqual(files["main.py"], script)
        self.assertEqual((self.path / "分析.docx").read_bytes(), before)
        doc = Document(io.BytesIO(files["分析.docx"]))
        self.assertEqual(doc.paragraphs[1].text, "🧪 现象很好。第二组读数未见异常。")
        self.assertEqual(doc.paragraphs[2].text, "总量 = 70 kWh。")
        with ZipFile(io.BytesIO(files["results.zip"])) as packed:
            self.assertEqual(packed.read("result/分析.docx"), files["分析.docx"])
            self.assertEqual(packed.read("src/main.py"), script)
        self.assertFalse(self.api.homework_accept_annotations(*self.key, res["token"], [2])["success"])
        self.lms.account.assert_not_called()
        self.flow.run("restore", self.task.id, task["version"], self.version)
        self.assertEqual(before, _verified_files(self.folder, self.saved())["分析.docx"])

    def test_zip_only_delete_and_replace_by_id(self):
        contents = {"dir/实验.md": "多余文字。重复词。重复词。", "data.csv": "12,3"}
        self.install({"工程.zip": archive(**contents)})
        doc = self.document(0)
        self.assertEqual(doc["member"], "dir/实验.md")
        comments = [comment(doc["text"], "重复词", "换成结论", last=True),
                    comment(doc["text"], "多余文字。", "删除")]
        with patch("homework_engines.annotate", return_value="```json\n" + reply("结论", "") + "\n```"):
            res = self.api.homework_suggest(*self.key, payload(doc, comments))
        self.assertTrue(res["success"], res)
        self.assertTrue(self.api.homework_accept_annotations(*self.key, res["token"], [2, 1])["success"])
        files = _verified_files(self.folder, self.saved())
        with ZipFile(io.BytesIO(files["工程.zip"])) as z:
            self.assertEqual(z.read("data.csv"), b"12,3")
            self.assertEqual(z.read("dir/实验.md").decode(), "重复词。结论。")

    def test_unusable_inputs_do_not_reach_model(self):
        self.install({"原文.txt": "甲词和乙词\n其他班级".encode()})
        doc = self.document()
        c = comment(doc["text"], "甲词", "改成示例")
        with patch("homework_engines.annotate") as ask:
            for bad in ([], [c, c], [dict(c, start=False)], [dict(c, end=5)],
                        [dict(c, quote="乙词")], [dict(c, note=" ")], [dict(c, note="a"*1001)],
                        [dict(c, note="password=sample-user-password")],
                        [comment(doc["text"], "乙词\n其他", "改一下")]):
                self.assertFalse(self.api.homework_suggest(*self.key, payload(doc, bad))["success"])
            for changed in (dict(doc, index=1), dict(doc, member="../../bad"), dict(doc, digest="stale")):
                self.assertFalse(self.api.homework_suggest(*self.key, payload(changed, [c]))["success"])
            self.flow.state["api_model"] = "new"
            _save(self.flow.index, self.flow.state)
            self.assertFalse(self.api.homework_suggest(*self.key, payload(doc, [c]))["success"])
            ask.assert_not_called()

    def test_stale_files_cannot_be_saved_and_invalid_accept_does_not_consume_token(self):
        self.install({"稿件.txt": b"FOO", "main.py": b"pass"})
        doc = self.document()
        args = payload(doc, [comment("FOO", "FOO", "换为 bar")])
        with patch("homework_engines.annotate", return_value=reply("bar")) as ask:
            res = self.api.homework_suggest(*self.key, args)
            self.assertTrue(res["success"], res)
            for token, ids in [("other", [1]), (res["token"], []), (res["token"], [True]),
                               (res["token"], [1, 1]), (res["token"], [2])]:
                self.assertFalse(self.api.homework_accept_annotations(*self.key, token, ids)["success"])
            (self.path / "main.py").write_text("new-local-data")
            self.assertFalse(self.api.homework_accept_annotations(*self.key, res["token"], [1])["success"])
            self.assertFalse(self.api.homework_suggest(*self.key, args)["success"])
            ask.assert_called_once()
            self.assertEqual(self.saved()["version"], self.version)

    def test_malformed_edits_are_rejected_as_one_batch(self):
        self.install({"稿件.md": b"one two"})
        doc = self.document()
        args = payload(doc, [comment("one two", x, "改") for x in ("one", "two")])
        for raw in ("not json", reply("a"), reply("a", "b").replace('"id": 2', '"id": 1'),
                    reply("a", "b").replace('"id": 1', '"id": true'), reply("a\nb", "q"),
                    reply("a", "b").replace('"id": 1', '"id": 2,"id": 1'),
                    '{"files":[],"edits":[]}'):
            with patch("homework_engines.annotate", return_value=raw) as ask:
                result = self.api.homework_suggest(*self.key, args)
            self.assertFalse(result["success"], result)
            ask.assert_called_once()
        self.assertEqual(self.saved()["version"], self.version)

    def test_generated_pdf_retains_source_and_external_pdf_not_rewritten(self):
        output = self.base / "original"
        output.mkdir()
        content = "# 实验\n实验情况一般。"
        data = dict(complete=True, checks=[], zip="", files=[dict(name="报告.pdf", content=content)])
        result = homework_ai.generate(title="实验", course="统计", description="概述", context="",
                                      output=output, materials=[], ask=lambda **kwargs: json.dumps(data))
        before = result["files"][0].read_bytes()
        self.install({"报告.pdf": before})
        self.assertFalse(self.api.homework_annotation_document(*self.key)["success"])
        self.install({"报告.pdf": before}, pdf_sources=result["pdf_sources"])
        self.assertNotIn("pdf_sources", self.service.state()["tasks"][0])
        doc = self.document()
        args = payload(doc, [comment(doc["text"], "一般", "具体说明")])
        with patch("homework_engines.annotate", return_value=reply("受样本量限制")):
            res = self.api.homework_suggest(*self.key, args)
        self.assertTrue(res["success"], res)
        accepted = self.api.homework_accept_annotations(*self.key, res["token"], [1])
        self.assertTrue(accepted["success"], accepted)
        self.assertNotEqual(before, _verified_files(self.folder, self.saved())["报告.pdf"])
        self.version = accepted["version"]
        self.key = self.task.id, self.version
        self.assertIn("受样本量限制", self.document()["text"])

    def test_stopping_late_api_response_cannot_return_proposal(self):
        self.install({"稿件.txt": b"text"})
        doc = self.document()
        args = payload(doc, [comment("text", "text", "改")])
        started, finish = threading.Event(), threading.Event()
        def wait(**kwargs):
            started.set()
            finish.wait(4)
            return reply("edited")
        output = []
        worker = threading.Thread(target=lambda: output.append(self.api.homework_suggest(*self.key, args)))
        with patch("homework_engines.annotate", side_effect=wait):
            worker.start()
            try:
                self.assertTrue(started.wait(3))
                self.assertTrue(self.service.state()["can_cancel"])
                self.assertFalse(self.api.homework_suggest(*self.key, args)["success"])
                self.assertFalse(self.service.action("sync")["success"])
                self.assertTrue(self.service.action("cancel")["success"])
            finally:
                finish.set()
                worker.join(4)
        self.assertFalse(output[0]["success"])
        self.assertFalse(self.service.state()["busy"])
        self.assertEqual(self.service._proposals, {})
        self.assertEqual(self.saved()["version"], self.version)

    def test_experiment_checks_are_not_blindly_inherited(self):
        self.install({"报告.txt": "总量 = 70 kWh".encode()},
                     runs=[dict(kind="experiment", output="总量 = 70 kWh", verified=True, report_check="passed")])
        doc = self.document()
        with patch("homework_engines.annotate", return_value=reply("80")):
            res = self.api.homework_suggest(*self.key, payload(doc, [comment(doc["text"], "70", "改数值")]))
        self.assertTrue(self.api.homework_accept_annotations(*self.key, res["token"], [1])["success"])
        self.assertEqual(self.saved()["status"], "blocked")
        self.assertEqual(self.saved()["runs"][0]["report_check"], "failed")
        self.assertEqual(self.saved()["runs"][0]["output"], "总量 = 70 kWh")

    def test_poll_during_atomic_save_rechecks_zero_links_but_rejects_aliases(self):
        orphan = Mock(st_mode=stat.S_IFREG, st_nlink=0)
        path = Mock()
        for mode, links in [(stat.S_IFREG, 1), (stat.S_IFREG, 2), (stat.S_IFLNK, 1)]:
            path.lstat.side_effect = [orphan, Mock(st_mode=mode, st_nlink=links, st_file_attributes=0)]
            if mode == stat.S_IFREG and links == 1:
                self.assertTrue(homework_jobs.regular(path))
            else:
                with self.assertRaises(ValueError):
                    homework_jobs.regular(path)

    @unittest.skipUnless(os.getenv("CHANGKE_TEST_UI") == "1", "需本机 Chromium 执行离线界面测试")
    def test_browser_to_real_document_with_stubbed_model(self):
        import shutil
        from playwright.sync_api import sync_playwright
        from test_annotation_ui import select

        self.install({"分析.zip": archive(**{"报告.docx": word(), "main.py": b"pass"})}, finalized=False)
        # Run the actual bridge against an ephemeral account; only the network is replaced.
        with sync_playwright() as pw, patch("homework_engines.annotate",
                                           return_value=reply("无显著偏差", "用电总量")) as ask:
            chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("msedge")
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
            page = browser.new_page(offline=True)
            page.set_default_timeout(5500)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            for rpc in ("homework_state", "homework_annotation_document", "homework_suggest",
                        "homework_accept_annotations"):
                page.expose_function(rpc, getattr(self.api, rpc))
            page.add_init_script("""
                window.pywebview = {api: {
                    get_initial_state: async () => ({is_logged_in:true, user_name:"示例", download_dir:"example",
                        courses:[{course_id:2, name:"数据", semester:"第一学期"}]}),
                    homework_state: (...a) => window.homework_state(...a),
                    homework_annotation_document: (...a) => window.homework_annotation_document(...a),
                    homework_suggest: (...a) => window.homework_suggest(...a),
                    homework_accept_annotations: (...a) => window.homework_accept_annotations(...a)
                }};
            """)
            page.goto((Path(__file__).resolve().parents[1] / "gui/index.html").as_uri())
            page.locator(".agenda-item").first.click()
            page.click("#annotationOpen")
            page.wait_for_selector(".annotation-empty")
            for quote, instruction in [("很好", "用实验术语"), ("总量", "明确统计对象")]:
                select(page, quote)
                page.click("#annotationPopup")
                page.locator("#annotationList textarea").last.fill(instruction)
            page.click("#annotationSend")
            page.wait_for_selector("#annotationAccept")
            page.click("#annotationAccept")
            page.wait_for_function("() => document.getElementById('taskPreview').textContent.includes('用电总量')")
            self.assertIn("现象很好。第二组现象无显著偏差", page.inner_text("#taskPreview"))
            self.assertEqual(errors, [])
            ask.assert_called_once()
            self.assertEqual(len(ask.call_args.kwargs["task"]["comments"]), 2)
            browser.close()
        with ZipFile(io.BytesIO(_verified_files(self.folder, self.saved())["分析.zip"])) as packed:
            self.assertEqual(packed.read("main.py"), b"pass")
            self.assertIn("用电总量", Document(io.BytesIO(packed.read("报告.docx"))).paragraphs[2].text)
