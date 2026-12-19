"""Opt in with CHANGKE_TEST_UI=1. No account, network, disk downloads or inference."""
import json
import os
from pathlib import Path
import shutil
import unittest

import homework_engines
from dashboard import enrich, parse_due


@unittest.skipUnless(os.getenv("CHANGKE_TEST_UI") == "1", "需本机 Chromium 执行离线界面测试")
class WorkbenchUI(unittest.TestCase):
    def test_student_workspace_settings_and_download_progress(self):
        from playwright.sync_api import sync_playwright

        fixture = dict(
            tasks=[dict(id="1-2", course="测试课程", title="统计实验", due_at="", kind="homework",
                        description="只读", status="generated", message="", preview="<img src=x onerror=alert(1)>",
                        materials=[], files=["报告.docx"], checks=[], version="abc", folder="", updated_at="")],
            last_sync="", auto=False, live=False, busy=False, engine="gemini", ai_ready=True,
        )
        fixture["today"] = "2027-01-01"
        fixture["tasks"][0].update(due_at="2027-01-02 20:00", history=[dict(
            version="old", files=["旧稿.docx"], updated_at="2026-12-31 17:30")])
        for i in range(2):
            fixture["tasks"].append(dict(fixture["tasks"][0], id=f"1-{i+3}", title=f"作业{i+1}", status="ready",
                                         files=[], preview="", has_images=bool(i), version=str(i)))
        enrich(fixture["tasks"], parse_due("2027-01-01 09:00"))
        for name in ("deepseek", "gemini"):
            catalog, note = homework_engines.catalog(name)
            for key, value in dict(ready=True, model=catalog[0]["id"], effort="", models=catalog,
                                   models_note=note).items():
                fixture[name + "_" + key] = value
        mock = """
        window.calls = [];
        window.pywebview = {api:{
          open_course: async id => {window.openedCourse = id; return true},
          get_initial_state: async () => ({is_logged_in:true, user_name:"示例", download_dir:"example",
            courses:[{course_id:1, name:"测试课程", semester:"第一学期"}]}),
          homework_state: async () => JSON.parse(JSON.stringify(data)),
          homework_action: async (action, id, version) => {
            calls.push([action, id, version]);
            if (action.startsWith("engine_")) data.engine = action.substring(7);
            if (action.endsWith("_settings")) {
              data[data.engine + "_model"] = id;
              data[data.engine + "_effort"] = version;
            }
            if (action === "test_engine") return {success:false, error:"当前 Google 账号无 Gemini CLI 使用权限。"};
            return {success:true};
          },
          set_deepseek_key: async () => ({success:true}),
          preview_download: async () => ({items:[
            {token:"ok", file_name:"讲义.pdf", file_size:3210, status:"new", allowed:true},
            {token:"large", file_name:"资料.pdf", file_size:1000000000, status:"new", allowed:true},
            {token:"old", file_name:"已下载.docx", file_size:100, status:"downloaded", allowed:true},
            {token:"no", file_name:"受限.pdf", file_size:10, status:"restricted", allowed:false},
            {token:"app", file_name:"安装包.exe", file_size:10, status:"new", allowed:true}]}),
          logout: async () => ({success:true}),
          set_reminders: async on => {data.reminders = on; return true},
          start_download: async tokens => {calls.push(tokens); window.onDownloadEvent({type:"progress", percent:19,
            course_name:"测试课程", course_index:1, total_courses:1, current_file:"附件.zip",
            bytes_total:100, bytes_done:42, file_percent:42, speed:"2 MiB/s"})},
          cancel_download: async () => window.onDownloadEvent({type:"finished", cancelled:true})
        }};
        """
        with sync_playwright() as pw:
            chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("msedge")
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
            page = browser.new_page(offline=True)
            page.set_default_timeout(4000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("window.data=" + json.dumps(fixture) + ";" + mock)
            page.goto((Path(__file__).resolve().parents[1] / "gui/index.html").as_uri())
            page.wait_for_selector("#agendaRows .agenda-item")
            self.assertEqual(page.locator(".agenda-item").count(), 3)
            page.click("#homePrefs")
            page.check("#manageBody input")
            page.click("#manageApply")
            self.assertTrue(page.evaluate("data.reminders"))
            page.click("#today")
            self.assertFalse(page.locator(".agenda-item").count())
            page.click("#allDates")
            page.locator(".agenda-item").first.click()
            page.wait_for_selector("#goSubmit")
            self.assertFalse(page.locator("#taskApprove, [data-filter=review]").count())
            self.assertNotIn("验收", page.locator("body").text_content())
            self.assertTrue(page.is_hidden("#taskSubmit"))
            self.assertIn("本机", page.inner_text("#actionHint"))
            page.click("[data-filter=generated]")
            self.assertEqual(page.locator(".task-row").count(), 1)
            self.assertEqual(page.inner_text("#taskStatus"), "已生成")
            page.click("#goSubmit")
            self.assertEqual(page.evaluate("openedCourse"), 1)
            self.assertFalse(page.evaluate("calls"))
            page.click("#taskEdit")
            self.assertTrue(page.is_hidden("#goSubmit"))
            self.assertTrue(page.is_visible("#taskFeedback"))
            page.click("#taskEdit")
            page.click("[data-filter=active]")
            self.assertFalse(page.locator("#taskPreview img").count())
            for width, height in ((960, 620), (1120, 740), (1600, 980)):
                page.set_viewport_size(dict(width=width, height=height))
                self.assertTrue(page.evaluate("document.body.scrollWidth<=innerWidth && document.body.scrollHeight<=innerHeight"))
            page.click("#engineOpen")
            page.select_option("#codexEffort", "medium")
            self.assertTrue(page.is_disabled("#engineTest"))
            page.click("#codexSave")
            page.click("#engineTest")
            self.assertIn("无 Gemini CLI 使用权限", page.inner_text("#engineError"))
            page.click("input[value=deepseek]")
            page.fill("#providerKey", "fixture-not-a-key")
            page.click("#keyApply")
            page.wait_for_selector("#keyResult")
            self.assertEqual(page.input_value("#providerKey"), "")
            page.select_option("#codexEffort", "max")
            page.click("#codexSave")
            page.click("#engineClose")
            self.assertEqual(page.evaluate("calls"), [
                ["gemini_settings", fixture["gemini_model"], "medium"], ["test_engine", "", ""],
                ["engine_deepseek", "", ""], ["deepseek_settings", fixture["deepseek_model"], "max"]])
            page.click("#historyOpen")
            self.assertTrue(page.is_disabled("#manageApply"))
            page.check("#manageBody input")
            page.click("#manageApply")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["restore", "1-2", "abc"])
            page.click("#checkReceipt")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["reconcile", "1-2", "abc"])
            # All actions are local JS doubles. Even explicit mode needs the current file list.
            page.evaluate("data.live = true")
            page.click("#checkReceipt")
            page.wait_for_selector("#taskSubmit")
            page.click("#taskSubmit")
            self.assertIn("报告.docx", page.inner_text("#manageBody"))
            page.click("#manage .shell-footer [data-close]")
            self.assertFalse(page.evaluate('calls.some(c => c[0] === "submit")'))
            page.click("#taskSubmit")
            page.click("#manageApply")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["submit", "1-2", "abc"])
            self.assertEqual(page.evaluate('calls.filter(c => c[0] === "submit").length'), 1)
            page.click("#taskBatch")
            self.assertEqual(page.locator("#manageBody input:disabled").count(), 1)
            page.click("#manageApply")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["prepare_selected", {"1-3":"0"}, ""])
            page.locator(".task-row").last.click()
            self.assertTrue(page.is_disabled("#taskGenerate"))
            page.click("#taskEdit")
            page.fill("#taskFeedback", "图中任务说明")
            self.assertTrue(page.is_disabled("#taskGenerate"))
            page.check("#confirmTranscript")
            page.click("#taskGenerate")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["generate_text", "1-4", "1"])
            page.click("[aria-controls=downloads]")
            self.assertTrue(page.is_disabled("#btnStart"))
            page.click(".course-row")
            page.click("#btnStart")
            self.assertEqual(page.locator("#fileRows input:checked").count(), 1)
            self.assertTrue(page.is_disabled(".restricted input"))
            page.fill("#fileSearch","安装")
            self.assertIn("筛选外", page.inner_text("#fileSummary"))
            page.click("#fileConfirm")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["ok"])
            self.assertEqual(page.inner_text("#currentFileSpeed"), "42% · 2 MiB/s")
            page.click("#btnStart")
            self.assertEqual(page.inner_text("#overallStatusText"), "下载已停止")
            self.assertEqual(page.inner_text("#overallPercentText"), "19%")
            page.evaluate('window.onDownloadEvent({type:"finished",failed:1})')
            self.assertIn("部分文件未完成", page.inner_text("#overallStatusText"))
            self.assertEqual(page.inner_text("#overallPercentText"), "19%")
            page.click("#btnLogin")
            page.click("#manageApply")
            page.wait_for_selector("#welcomeLogin")
            self.assertTrue(page.is_disabled("#homeNav"))
            self.assertFalse(page.locator(".agenda-item").count())
            self.assertFalse(errors)
            browser.close()
