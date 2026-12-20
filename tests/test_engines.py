"""Provider compatibility is exercised offline. No real keys, student data or network."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from docx import Document
from PIL import Image

import homework_ai
import homework_codex
import homework_engines
import homework_gemini
from homework_lms import Assignment
from homework_models import EngineUnavailable
from homework_service import HomeworkService
from homework_skill import guidance
from homework_workflow import HomeworkWorkflow
from main import main

KEY = "sk-private-test-key"
WORD = json.dumps(dict(complete=True, checks=[], files=[
    {"name": "统计.docx", "content": "# 测量数据分析\n平均值=5\n极差=6\n测量值等间隔分布。"}], zip=""))


def response(raw=WORD, status=200):
    r = requests.Response()
    r.status_code = status
    r._content = json.dumps({"choices":[{"finish_reason":"stop", "message":{
        "content":raw,"reasoning_content":"private internal text"}}]}).encode()
    return r


class ProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Match the canonical workspace paths used by the application. Windows
        # runners can expose TEMP through a short directory alias (RUNNER~1).
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, {"CHANGKE_STUDENT_NAME": "not-for-probes", "CHANGKE_STUDENT_ID":"not-for-probes",
                                     "CHANGKE_LAB_IMAGE":"not-for-probes"}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    @patch("requests.Session.send", return_value=response())
    def test_deepseek_key_only_in_auth_header_and_effort_on_wire(self, send):
        for effort in ("", "none", "low", "high", "max"):
            with self.subTest(effort=effort):
                note = homework_engines.test_engine("deepseek", "deepseek-flash", effort, api_key=KEY)
                req = send.call_args.args[0]
                self.assertEqual(req.url, "https://api.deepseek.com/chat/completions")
                self.assertFalse(send.call_args.kwargs["allow_redirects"])
                self.assertEqual(req.headers["Authorization"], "Bearer " + KEY)
                self.assertNotIn("Cookie", req.headers)
                self.assertNotIn(KEY, str(req.body) + note)
                self.assertNotIn("not-for-probes", str(req.body))
                self.assertNotIn("private internal", note)
                body = json.loads(req.body)
                self.assertEqual(body["model"],"deepseek-flash")
                self.assertEqual(body["thinking"]["type"],"disabled" if effort=="none" else "enabled")
                self.assertEqual(body.get("reasoning_effort"),effort if effort in ("low","high","max") else None)
                prompt = body["messages"][0]["content"]
                self.assertIn("高分实验报告撰写与排版",prompt)
                self.assertIn("# 实验报告自检清单",prompt)
                self.assertNotIn("验收", prompt)
                self.assertNotIn("指导教师", prompt)
                self.assertIn("非学生填写区只读", prompt)
                self.assertIn("平均值 5",note)

    @patch("requests.Session.send")
    def test_deepseek_failures_do_not_leak_keys_or_fallback(self, send):
        with self.assertRaises(ValueError):
            homework_engines.test_engine("deepseek","deepseek-flash","medium",api_key=KEY)
        with self.assertRaises(ValueError):
            homework_engines.test_engine("deepseek","deepseek-flash","high")
        send.assert_not_called()
        for status in (200,302,400,401,402,429,503):
            send.return_value = response(KEY,status)
            with self.assertRaises(RuntimeError) as exc:
                homework_engines.test_engine("deepseek","deepseek-v4-pro","max",api_key=KEY)
            self.assertNotIn(KEY,str(exc.exception))
        self.assertEqual(send.call_count,7)

    @patch("main.get_authenticated_session")
    @patch("homework_gemini.ask",return_value=WORD)
    @patch("homework_gemini.detect",return_value=(True,"ok"))
    def test_cli_probe_is_independent_of_lms_and_uses_skill(self, detect, ask, login):
        model=homework_gemini.catalog()[0][0]["id"]
        with patch.object(sys,"argv",["main.py","--test-engine","--engine","gemini",
                                    "--model",model,"--effort","mid"]),patch("builtins.print"):
            main()
        login.assert_not_called()
        self.assertEqual(ask.call_args.kwargs["effort"],"medium")
        self.assertIn(guidance(),ask.call_args.kwargs["system"])
        self.assertNotIn("not-for-probes",str(ask.call_args.kwargs))
        ask.return_value=WORD.replace('=6','=1')
        with self.assertRaisesRegex(ValueError, "数值"):
            homework_engines.test_engine("gemini",model,"low")

    @patch("homework_service.homework_codex.detect",return_value=(False,"offline"))
    @patch("homework_service.homework_gemini.detect",return_value=(True,"cached"))
    @patch("homework_service.HomeworkLMS")
    @patch("homework_deepseek.ask",return_value=WORD)
    @patch("homework_gemini.ask",return_value=WORD)
    def test_desktop_save_switch_test_and_generate(self,gemini,deepseek,lms_class,detect,codex):
        lms=lms_class.return_value
        lms.account.return_value=71
        lms.todos.return_value=[Assignment(2,4,"课程","统计题","homework","","计算极差")]
        lms.detail.side_effect=lambda a:a
        lms.courseware.return_value=[]
        service=HomeworkService(None,71,directory=self.root)
        self.addCleanup(service.close)
        def run(*args):
            self.assertEqual(service.action(*args),{"success":True})
            stop=time.monotonic()+5
            while service.state()["busy"] and time.monotonic()<stop:
                time.sleep(.01)
            state=service.state()
            self.assertFalse(state["busy"])
            self.assertFalse(state["error"],state["error"])
            self.assertNotIn(KEY,str(state))
            self.assertNotIn(KEY,service.workflow.index.read_text(encoding="utf-8"))
            return state
        self.assertFalse(run("engine_deepseek")["ai_ready"])
        self.assertFalse(service.action("generate")["success"])
        self.assertTrue(service.set_deepseek_key(KEY)["success"])
        self.assertFalse(service.set_deepseek_key("invalid\r\ntest")["success"])
        self.assertFalse(service.action("deepseek_settings","deepseek-flash","medium")["success"])
        run("deepseek_settings","deepseek-v4-pro","max")
        deepseek.assert_not_called()
        self.assertIn("数值核对通过",run("test_engine")["test_result"])
        lms.account.assert_not_called()
        self.assertEqual(deepseek.call_args.kwargs["api_key"],KEY)
        self.assertEqual(deepseek.call_args.kwargs["effort"],"max")
        self.assertNotIn("not-for-probes",str(deepseek.call_args.kwargs))
        ready = run("sync")["tasks"][0]
        self.assertEqual(ready["status"], "ready")
        for selection in ({}, [], {ready["id"]: "expired"}):
            self.assertFalse(service.action("prepare_selected", selection)["success"])
        t=run("prepare_selected", {ready["id"]: ready["version"]})["tasks"][0]
        self.assertEqual(t["status"],"generated")
        self.assertIn("deepseek-v4-pro",t["model"])
        self.assertIn("high-score-lab-report",t["skill"])
        self.assertTrue(service.set_deepseek_key("")["success"])
        self.assertFalse(service.state()["deepseek_ready"])
        self.assertFalse(run("engine_gemini")["auto_generate"])
        self.assertTrue(service.set_gemini_key(KEY)["success"])
        gm=service.state()["gemini_models"][0]["id"]
        run("gemini_settings",gm,"low")
        self.assertIn("数值核对通过",run("test_engine")["test_result"])
        self.assertEqual(gemini.call_args.kwargs["api_key"],KEY)
        self.assertEqual(gemini.call_args.kwargs["effort"],"low")
        newer=run("generate",t["id"],t["version"])["tasks"][0]
        self.assertIn(gm,newer["model"])
        self.assertEqual(newer["status"],"generated")
        self.assertNotEqual(newer["version"], t["version"])
        self.assertEqual(newer["course_id"], 2)
        self.assertEqual(newer["history"][0]["version"], t["version"])
        self.assertNotIn("preview", newer["history"][0])
        recovered = run("restore", t["id"], newer["version"], t["version"])["tasks"][0]
        self.assertEqual(recovered["files"], t["files"])
        self.assertNotEqual(recovered["version"], t["version"])
        self.assertEqual(run("engine_deepseek")["deepseek_effort"],"max")
        lms.submissions.assert_not_called()

    @patch("homework_gemini.ask", return_value=WORD)
    @patch("homework_deepseek.ask", return_value=WORD)
    def test_picture_guard_precedes_request_on_both_text_engines(self, deepseek, gemini):
        for engine, ask in (("deepseek", deepseek), ("gemini", gemini)):
            with self.subTest(engine=engine):
                output = self.root / engine
                output.mkdir()
                args = dict(engine=engine, model=homework_engines.catalog(engine)[0][0]["id"],
                            effort="low", api_key=KEY, title="报告", course="课程", description="图示",
                            materials=[self.root / "材料.JPG"], context="", output=output, feedback="文字转录")
                with self.assertRaisesRegex(ValueError, "转录"):
                    homework_engines.generate(**args)
                ask.assert_not_called()
                result = homework_engines.generate(**args, transcribed=True)
                ask.assert_called_once()
                self.assertTrue(result["complete"])

    @patch("homework_service.HomeworkLMS")
    @patch("requests.Session.send")
    def test_pause_whole_batch_on_credentials_or_quota_error(self, send, lms_class):
        lms = lms_class.return_value
        lms.account.return_value = 71
        lms.todos.return_value = [Assignment(2, i, "课程", "统计题", "homework", "", "计算极差") for i in (4, 5)]
        lms.detail.side_effect = lambda a: a
        lms.courseware.return_value = []
        flow = HomeworkWorkflow(lms, 71, self.root)
        flow.deepseek_key = KEY
        flow.run("auto_generate_on", engine="deepseek")
        send.return_value = response(KEY, 402)
        with self.assertRaisesRegex(EngineUnavailable, "余额不足"):
            flow.run("sync", engine="deepseek")
        self.assertEqual(send.call_count, 1)
        state = flow.read()
        self.assertFalse(state["auto_generate"])
        self.assertNotIn("generating", state)
        self.assertEqual([t["status"] for t in state["tasks"].values()], ["ready", "ready"])
        send.return_value = response()
        flow.run("sync", engine="deepseek")
        original = flow.read()["tasks"]["2-4"]
        self.assertEqual(original["status"], "generated")
        send.return_value = response(KEY, 401)
        with self.assertRaisesRegex(EngineUnavailable, "密钥无效"):
            flow.run("generate", "2-4", original["version"], "修改", engine="deepseek")
        self.assertEqual(flow.read()["tasks"]["2-4"], original)
        lms.submissions.assert_not_called()

    def test_only_platform_sources_are_templates_across_engines(self):
        materials = []
        for name in ("本人报告.docx", "上版报告.docx", "作业模板.docx"):
            path = self.root / name
            doc = Document()
            doc.add_paragraph(path.stem)
            doc.save(path)
            materials.append(path)

        def capture(work, *_):
            job = json.loads((work / "input/task.json").read_text(encoding="utf-8"))
            seen.append(job["template"])
            return dict(complete=False, files=[], zip="", checks=["offline"])

        for engine in ("codex", "deepseek", "gemini"):
            for allowed in ([], materials[-1:]):
                with self.subTest(engine=engine, allowed=bool(allowed)):
                    output = self.root / (engine + str(len(allowed)))
                    output.mkdir()
                    args = dict(title="实验", course="课程", description="实验要求", output=output,
                                context="上版报告与个人材料", materials=materials, template_sources=allowed,
                                probe=True)
                    expected = {"p1": "作业模板"} if allowed else {}
                    if engine == "codex":
                        seen = []
                        with patch("homework_codex._run", side_effect=capture):
                            homework_codex.generate(**args)
                        self.assertEqual(seen, [expected])
                    else:
                        with patch("homework_" + engine + ".ask", return_value=WORD) as ask:
                            model = homework_engines.catalog(engine)[0][0]["id"]
                            homework_engines.generate(engine=engine, model=model, effort="low", **args)
                        self.assertEqual(ask.call_args.kwargs["task"]["template"], expected)

    def test_original_cover_and_tables_not_exposed_as_fill_targets(self):
        path = self.root / "实验报告原稿.docx"
        original = Document()
        original.add_paragraph("封面")
        original.add_table(rows=1, cols=1).cell(0, 0).text = "封面姓名"
        original.save(path)
        notes = []
        self.assertFalse(homework_ai._template([path], notes)[1])
        self.assertIn("已锁定", notes[0])
        original.add_page_break()
        original.add_paragraph("正文")
        original.add_table(rows=1, cols=1).cell(0, 0).text = "实验记录"
        original.save(path)
        doc, slots = homework_ai._template([path], [])
        self.assertEqual(set(slots), {"p3", "t2r1c1p1"})
        for key in ("p1", "p2", "t1r1c1p1"):
            with self.assertRaises(ValueError):
                homework_ai._fill_template(doc, slots, {key: "禁止修改"})
        data, _ = homework_ai._fill_template(doc, slots, {"p3": "实测结果"})
        result = Document(io.BytesIO(data))
        self.assertEqual(result.paragraphs[0].text, "封面")
        self.assertEqual(result.tables[0].cell(0, 0).text, "封面姓名")
        self.assertEqual(result.paragraphs[2].text, "实测结果")
        self.assertEqual(Document(path).paragraphs[2].text, "正文")

    def test_editable_word_table_and_unexplained_figure(self):
        data=io.BytesIO()
        Image.new("RGB",(60,60)).save(data,format="PNG")
        warnings=[]
        content = "表 1 参数\n| 编码 | 数值 | 备注 |\n| --- | ---: | :--- |\n| 0x0001 | -0.50 | a\\|b |\n" \
                  "数据与记录一致。\n![图 1 测试](pic.png)\n## 结论"
        d=Document(io.BytesIO(homework_ai._docx(content,{"pic.png":data.getvalue()},warnings)))
        table=d.tables[0]
        self.assertEqual([c.text for c in table.rows[1].cells],["0x0001","-0.50","a|b"])
        self.assertIn("FFF3C7",table._tbl.xml)
        self.assertTrue(table._tbl.xpath(".//w:tblHeader"))
        self.assertTrue(d.paragraphs[0].paragraph_format.keep_with_next)
        self.assertIn("缺少对应分析",warnings[0])
