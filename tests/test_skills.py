"""Use real RPCs, a temporary account and simulated model transports. No school writes."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gui_bridge import JSApi
from homework_lms import Assignment
from homework_service import HomeworkService
from homework_workflow import HomeworkWorkflow
import homework_skill as skill
import homework_skill_library as library


def item(name="数据规范", text="记录缺测值", scope="report", engines=(), **options):
    return dict(name=name, text=text, enabled=True, engines=list(engines), scope=scope, **options)


REPLY = json.dumps(dict(files=[dict(name="报告.txt", content="观察到阴天")], checks=[], complete=True))


class Skills(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.lms = Mock()
        self.lms.account.return_value = 42
        self.task = Assignment(2, 3, "地理", "天气实验报告", "homework", "", "分析记录并写出报告")
        self.lms.todos.return_value = [self.task]
        self.lms.detail.return_value = self.task
        self.lms.courseware.return_value = []
        # Node and Chromium on Windows need SystemRoot and the normal runtime paths.
        # Retain the browser environment while isolating all model and app settings.
        env = {k: v for k, v in os.environ.items() if not k.startswith(
            ("CHANGKE_", "OPENAI_", "CODEX_", "GEMINI_", "DEEPSEEK_", "ANTIGRAVITY_", "GOOGLE_"))}
        env.update(CHANGKE_AI_BASE_URL="http://localhost:8888/v1", CHANGKE_AI_MODEL="local", CHANGKE_AI_KEY="fake")
        for p in (patch.dict(os.environ, env, clear=True),
                  patch("homework_service.HomeworkLMS", return_value=self.lms),
                  patch("homework_service.HomeworkService._detect", return_value=(True, "", [], "")),
                  patch("homework_gemini.detect", return_value=(True, "")),
                  patch("homework_antigravity.detect", return_value=(True, "")),
                  patch("requests.Session.send", side_effect=AssertionError("unexpected network access")),
                  patch("homework_workflow.LiveSubmission", side_effect=AssertionError("unexpected submission"))):
            p.start()
            self.addCleanup(p.stop)
        self.api = JSApi()
        self.api._window = Mock()
        self.login()
        self.root = self.service.workflow.root
        self.path = self.root / ".skills.json"

    def login(self, account=42):
        self.api._homework = self.service = HomeworkService(None, account, directory=self.base)
        self.addCleanup(self.service.close)
        self.data = self.api.homework_skills()
        self.assertTrue(self.data["success"])

    def change(self, action, payload=None, *, ok=True):
        result = self.api.homework_skill_change(self.data["revision"], action, payload or {})
        self.assertEqual(result["success"], ok, result.get("error"))
        if ok:
            self.data = result
        else:
            self.assertEqual(self.api.homework_skills(), self.data)
        return result

    def preview(self, kind="file", value=""):
        return self.api.homework_skill_preview(self.data["revision"], kind, value)

    def test_builtin_account_delete_restore_and_immutable_body(self):
        guide, = self.data["skills"]
        self.assertTrue(guide["builtin"] and guide["enabled"])
        self.assertEqual(guide["text"], skill.guidance())
        self.assertFalse(self.path.exists())
        self.change("edit", item(id=skill.NAME), ok=False)
        self.change("edit", item(guide["name"], guide["text"], "all", ["api"], id=skill.NAME))
        self.assertNotIn(guide["text"][:50], self.path.read_text("utf-8"))
        self.change("toggle", dict(id=skill.NAME, enabled=False))
        self.assertFalse(library.selection(self.root, "api").items)
        self.change("delete", dict(id=skill.NAME))
        self.login()
        self.assertFalse(self.data["skills"])
        with skill.use(library.selection(self.root, "gemini")):
            system = skill.for_stage({}, "report")
            self.assertNotIn("高分实验报告撰写与排版", system)
            self.assertIn("禁止代为提交", system)
        self.login(99)
        self.assertEqual(self.data["skills"], [guide])
        self.login()
        self.change("restore")
        self.assertEqual(self.data["skills"], [guide])
        self.change("restore", ok=False)

    def test_native_selection_only_preview_and_import_copy(self):
        choose = self.api._window.create_file_dialog
        file = self.base / "习惯.txt"
        file.write_text("说明结论的适用范围", encoding="utf-8")
        self.assertFalse(self.preview(value=str(file))["success"])
        choose.assert_not_called()
        choose.return_value = None
        self.assertTrue(self.preview()["cancelled"])
        choose.return_value = (str(file),)
        self.assertFalse(self.preview(kind="folder")["success"])
        result = self.preview()
        self.assertFalse(self.path.exists())
        self.assertNotIn(str(self.base), str(result))
        file.unlink()
        fields = item(result["name"], result["text"] + "。", token=result["token"])
        self.change("add", dict(fields, source="伪造"), ok=False)
        self.change("add", fields)
        self.login()
        saved = self.data["skills"][-1]
        self.assertEqual(saved["source"], file.name)
        self.assertEqual(saved["text"], fields["text"])
        self.change("add", dict(fields, name="另一条"), ok=False)
        self.change("edit", item("写作偏好", "注明单位", "all", ["codex"], id=saved["id"]))
        self.assertEqual(self.data["skills"][-1]["source"], file.name)
        self.change("delete", dict(id=saved["id"]))
        self.assertNotIn("注明单位", self.path.read_text("utf-8"))

    def test_old_preview_wrong_account_and_concurrent_writers(self):
        first = self.service
        revision = self.data["revision"]
        self.login(43)
        self.assertTrue(self.api.homework_skill_change(revision, "prompt", dict(prompt="旧账号"))["stale"])
        self.login()
        url = "https://github.com/test/report"
        def fetch(_url):
            first.skill_change(revision, "prompt", dict(prompt="另一个窗口"))
            return dict(name="表格", text="只写一次", source=url)
        with patch("homework_skill_sources.github", side_effect=fetch):
            self.assertTrue(self.preview("github", url)["stale"])
        self.assertTrue(self.api.homework_skill_change(revision, "restore", {})["stale"])
        self.assertFalse(self.service._skill_previews)
        self.assertEqual(self.api.homework_skills()["prompt"], "另一个窗口")

    def test_busy_invalid_and_oversized_inputs_never_overwrite_settings(self):
        self.change("prompt", dict(prompt="留用"))
        self.service._busy = True
        self.assertFalse(self.api.homework_skill_change(self.data["revision"], "prompt", dict(prompt=""))["success"])
        self.service._busy = False
        with HomeworkWorkflow(self.lms, 42, self.base).lock:
            self.change("delete", dict(id=skill.NAME), ok=False)
        for prompt in ("x" * 8001, "sk-" + "a"*30, "secret\x00", None):
            res = self.change("prompt", dict(prompt=prompt), ok=False)
            self.assertNotIn("a"*30, str(res))
        for bad in (dict(engines=["cli"]), dict(engines=[{}]), dict(enabled=1), dict(scope="x"),
                    dict(name="   "), dict(text="x"*40001), dict(id="malicious")):
            self.change("add", dict(item(), **bad), ok=False)
        self.change("add", item("一", "甲"*32000, engines=["api"]))
        self.change("add", item("二", "乙"*32000, engines=["api"]), ok=False)
        self.change("add", item("二", "乙"*32000, engines=["gemini"]))
        self.change("prompt", dict(prompt=""))
        self.assertFalse(self.data["prompt"])

    def test_damaged_file_or_link_never_silently_reenables_default(self):
        self.path.write_text('{"prompt":"private"}', encoding="utf-8")
        self.assertFalse(self.api.homework_skills()["success"])
        with self.assertRaisesRegex(ValueError, "skills.json"):
            library.selection(self.root, "api")
        self.path.unlink()
        target = self.base / "sensitive"
        target.write_text("private", encoding="utf-8")
        try:
            self.path.symlink_to(target)
        except OSError:
            return  # Windows installations without link privileges
        self.assertFalse(self.api.homework_skills()["success"])
        self.assertFalse(self.api.homework_skill_change(self.data["revision"], "prompt", dict(prompt=""))["success"])
        self.assertEqual(target.read_text("utf-8"), "private")

    def test_stage_filters_probe_and_context_reset_on_error(self):
        self.change("prompt", dict(prompt="用户总提示"))
        self.change("add", item())
        self.change("add", item("通用", "全程偏好", "all"))
        with self.assertRaises(InterruptedError), skill.use(library.selection(self.root, "api")):
            for stage, task, report in [
                    ("plan", {"title": "实验报告", "verification": "required"}, False),
                    ("plan", {"title": "只交报告"}, True), ("answer", {}, False),
                    ("report", {}, True), ("repair", {}, False)]:
                system = skill.for_stage(task, stage)
                self.assertIn("用户总提示", system)
                self.assertIn("全程偏好", system)
                self.assertEqual("记录缺测值" in system, report)
                self.assertEqual("高分实验报告撰写与排版" in system, report)
            self.assertNotIn("用户总提示", skill.for_stage({}, "probe"))
            raise InterruptedError
        self.assertNotIn("全程偏好", skill.for_stage({}, "report"))

    def test_report_request_in_attachment_when_first_turn_can_deliver(self):
        import homework_ai
        import homework_codex
        self.change("add", item())
        for engine in ("api", "codex"):
            output = self.base / engine
            output.mkdir()
            args = dict(title="第三次作业", course="课程", description="见附件", context="题目节选",
                        materials=[], output=output, verification_guide="只需提交实验报告", image="student:1")
            with skill.use(library.selection(self.root, engine)), self.subTest(engine=engine):
                if engine == "api":
                    ask = Mock(return_value=REPLY)
                    homework_ai.generate(**args, ask=ask)
                    self.assertNotIn("requirements_text", ask.call_args.kwargs["task"])
                    prompt = ask.call_args.kwargs["system"]
                else:
                    with patch("homework_codex._run", side_effect=InterruptedError) as ask:
                        with self.assertRaises(InterruptedError):
                            homework_codex.generate(**args)
                        prompt = ask.call_args.args[2]
                self.assertIn("记录缺测值", prompt)
                ask.assert_called_once()

    def test_real_workflow_per_provider_from_saved_preferences(self):
        self.change("prompt", dict(prompt="用户总提示"))
        self.change("add", item())
        self.change("add", item("特定", "仅用于两个引擎", "all", ["gemini", "codex"]))
        self.change("delete", dict(id=skill.NAME))
        flow = HomeworkWorkflow(self.lms, 42, self.base)
        flow.run("sync", prepare=False)
        def saved():
            return flow.read()["tasks"][self.task.id]
        def codex(work, *_):
            (work / "result/report.txt").write_bytes(b"ok")
            return dict(complete=True, files=[dict(name="report.txt", source="report.txt", format="text")],
                        checks=["ok"], zip="", runs=[])
        for engine, model, endpoint in [
                ("api", "local", "homework_ai._chat"), ("deepseek", "deepseek-flash", "homework_deepseek.ask"),
                ("gemini", "gemini-3.8-flash", "homework_gemini.ask"),
                ("antigravity", "gemini-helium", "homework_antigravity.ask"),
                ("codex", "test", "homework_codex._run")]:
            with self.subTest(engine=engine), patch(endpoint, return_value=REPLY) as invoke:
                if engine == "codex":
                    invoke.side_effect = codex
                flow.engine_override = model, "high"
                flow.run("generate", self.task.id, saved()["version"], engine=engine)
                self.assertEqual(saved()["status"], "generated", saved().get("last_error") or saved()["message"])
                invoke.assert_called_once()
                prompt = invoke.call_args.args[2] if engine == "codex" else invoke.call_args.kwargs["system"]
                self.assertIn("用户总提示", prompt)
                self.assertIn("记录缺测值", prompt)
                self.assertNotIn("高分实验报告撰写与排版", prompt)
                self.assertNotIn(skill.NAME, saved()["skill"])
                self.assertEqual("仅用于两个引擎" in prompt, engine in ("gemini", "codex"))
                for private in ("用户总提示", "记录缺测值"):
                    self.assertNotIn(private, str(self.service.state()))
                    self.assertNotIn(private, str(flow.read()) + str(flow.jobs.read()))


    @unittest.skipUnless(os.getenv("CHANGKE_TEST_UI") == "1", "需本机 Chromium 执行离线界面测试")
    def test_native_file_to_engine_prompt_through_real_desktop_bridge(self):
        import shutil
        from playwright.sync_api import sync_playwright

        file = self.base / "示例.md"
        file.write_text("# 统计偏好\n正文写出数据来源", encoding="utf-8")
        self.api._window.create_file_dialog.return_value = (str(file),)
        with sync_playwright() as pw:
            chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("msedge")
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
            page = browser.new_page(offline=True)
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            for rpc in ("homework_state", "homework_skills", "homework_skill_change", "homework_skill_preview"):
                page.expose_function(rpc, getattr(self.api, rpc))
            page.add_init_script("""
                window.pywebview = {api: {
                    get_initial_state: async () => ({is_logged_in:true, user_name:"示例", download_dir:"example",
                        courses:[{course_id:2, name:"数据", semester:"第一学期"}]}),
                    homework_state: (...a) => window.homework_state(...a),
                    homework_skills: (...a) => window.homework_skills(...a),
                    homework_skill_change: (...a) => window.homework_skill_change(...a),
                    homework_skill_preview: (...a) => window.homework_skill_preview(...a)
                }};
            """)
            page.goto((Path(__file__).resolve().parents[1] / "gui/index.html").as_uri())
            page.click("#engineOpen")
            page.click("#skillsOpen")
            page.fill("#skillsPrompt", "按时间顺序")
            page.click("#skillsPromptSave")
            page.click("#skillsFile")
            page.wait_for_selector("#skillEditor")
            self.assertIn("正文写出数据来源", page.input_value("#skillText"))
            page.check('#skillEngines input[value="api"]')
            page.click("#skillSave")
            page.wait_for_selector("#skillsList li:nth-child(2)")
            page.click("#skillsClose")
            browser.close()
            self.assertEqual(errors, [])
        self.login()
        self.assertEqual(self.data["skills"][-1]["source"], file.name)
        for engine in ("api", "gemini"):
            with skill.use(library.selection(self.root, engine)):
                system = skill.for_stage({}, "report")
                self.assertIn("按时间顺序", system)
                self.assertEqual("正文写出数据来源" in system, engine == "api")
