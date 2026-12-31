"""Offline browser tests for the student prompt and Skill manager."""
import os
from pathlib import Path
import shutil
import unittest


MOCK = """
window.calls = [];
const builtin = {id:'high-score-lab-report', name:'高分实验报告', text:'优先引用实验日志与真实结果。',
  builtin:true, enabled:true, source:'内置 · bd0cb7f', scope:'report', engines:[]};
window.settings = {success:true, revision:'0', prompt:'', skills:[{...builtin}]};
window.pywebview = {api:{
  get_initial_state: async () => ({is_logged_in:true, user_name:"示例学生", download_dir:"example",
    courses:[{course_id:1, name:"测试课程", semester:"第一学期"}]}),
  homework_state: async () => ({tasks:[], last_sync:"", today:"2027-01-01", busy:false, engine:"deepseek",
    ai_ready:true, deepseek_ready:true, deepseek_model:"deepseek-flash",deepseek_models:[{id:"deepseek-flash",name:"DeepSeek Flash"}]}),
  homework_skills: async () => structuredClone(settings),
  homework_skill_preview: async (revision, kind, value) => {
    calls.push([revision,kind,value]);
    const preview = {success:true, token:'preview-'+kind, name:'课程实验', source:value||'本机',
      text:'<img src=x onerror="window.injected=true"> 保持术语一致'};
    if (window.delayed) return new Promise(resolve => {window.finish=()=>resolve(preview);});
    if (window.cancelled) return {success:false,cancelled:true};
    if (window.previewFailed) return {success:false,error:'无法读取文件'};
    return preview;
  },
  homework_skill_change: async (revision,action,payload) => {
    calls.push([revision,action,payload]);
    if (revision !== settings.revision) return {success:false, stale:true, error:'设置已变化'};
    if (action==='prompt') settings.prompt = payload.prompt;
    if (action==='add') settings.skills.push({...payload,id:'new',builtin:false});
    if (action==='restore') settings.skills.push({...builtin});
    if (action==='delete') settings.skills=settings.skills.filter(s=>s.id!==payload.id);
    if (action==='toggle'||action==='edit') Object.assign(settings.skills.find(s=>s.id===payload.id),payload);
    settings.revision = String(Number(settings.revision)+1);
    return structuredClone(settings);
  },
}};
"""


@unittest.skipUnless(os.getenv("CHANGKE_TEST_UI") == "1", "需本机 Chromium 执行离线界面测试")
class SkillsUI(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("msedge")
        browser = pw.chromium.launch(executable_path=chrome, headless=True)
        self.addCleanup(browser.close)
        self.page = page = browser.new_page(offline=True)
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        self.addCleanup(self.assertEqual, errors, [])
        page.add_init_script(MOCK)
        page.goto((Path(__file__).resolve().parents[1] / "gui/index.html").as_uri())
        page.click("#engineOpen")
        page.click("#skillsOpen")
        page.wait_for_selector("#skillsLibrary")

    def test_prompt_and_builtin(self):
        p = self.page
        p.fill("#skillsPrompt", "所有实验均使用中文")
        p.click("#skillsList .auto-switch input")
        self.assertEqual(p.evaluate("calls.at(-1)"), [
            "0", "toggle", {"id": "high-score-lab-report", "enabled": False}])
        p.click(".skill-summary")
        self.assertFalse(p.is_editable("#skillText"))
        self.assertFalse(p.is_editable("#skillName"))
        p.check("#skillEnabled")
        p.select_option("#skillScope", "all")
        p.click("#skillEngines input[value=gemini]")
        p.click("#skillEngines input[value=deepseek]")
        p.click("#skillSave")
        payload = p.evaluate("calls.at(-1)[2]")
        self.assertEqual(payload["scope"], "all")
        self.assertEqual(payload["engines"], ["gemini", "deepseek"])
        self.assertTrue(payload["enabled"])
        self.assertEqual(p.input_value("#skillsPrompt"), "所有实验均使用中文")
        self.assertEqual(p.evaluate("settings.prompt"), "")
        p.click("#skillsPromptSave")
        self.assertEqual(p.evaluate("settings.prompt"), "所有实验均使用中文")
        p.click("#skillsClear")
        p.click("#skillsPromptSave")
        self.assertEqual(p.evaluate("settings.prompt"), "")
        p.click(".skill-remove")
        p.click("#skillsCancel")
        self.assertFalse(p.is_visible("#skillsRestore"))
        p.click(".skill-remove")
        p.click("#skillsProceed")
        p.click("#skillsRestore")
        self.assertTrue(p.is_checked("#skillsList input"))

    def test_custom_and_reload(self):
        p = self.page
        p.click("#skillsCreate")
        p.fill("#skillName", "<b>分析方法</b>")
        p.fill("#skillText", "每组数据都要写明单位")
        p.click("#skillBack")
        p.click("#skillsCancel")
        p.click("#skillSave")
        self.assertEqual(p.evaluate("calls.at(-1)[2]"), dict(name="<b>分析方法</b>", text="每组数据都要写明单位",
                         token="", enabled=True, engines=[], scope="report"))
        self.assertEqual(p.locator("#skillsList b").count(), 0)
        p.locator(".skill-summary").last.click()
        p.fill("#skillName", "分析方法")
        p.evaluate("settings.revision = '123'")
        p.click("#skillSave")
        self.assertIn("设置已变化", p.inner_text("#skillsMessage"))
        self.assertEqual(p.input_value("#skillName"), "分析方法")
        p.click("#skillsReload")
        p.click("#skillsProceed")
        p.locator(".skill-summary").last.click()
        p.fill("#skillName", "分析方法")
        p.click("#skillSave")
        self.assertEqual(p.evaluate("calls.at(-1)[1]"), "edit")
        p.fill("#skillsPrompt", "修改尚未保存")
        p.keyboard.press("Escape")
        p.click("#skillsCancel")
        self.assertEqual(p.input_value("#skillsPrompt"), "修改尚未保存")

    def test_preview_and_reset(self):
        p = self.page
        p.evaluate("window.cancelled=true")
        p.click("#skillsFile")
        self.assertFalse(p.is_visible("#skillEditor"))
        p.evaluate("window.cancelled=false; window.previewFailed=true")
        p.click("#skillsFolder")
        self.assertIn("无法读取文件", p.inner_text("#skillsMessage"))
        p.evaluate("window.previewFailed=false")
        for button in ("#skillsFile", "#skillsFolder"):
            p.click(button)
            self.assertEqual(p.inner_text("#skillSource"), "本机")
            p.click("#skillBack")
            self.assertEqual(p.evaluate("settings.revision"), "0")
        p.click("#skillsGithub")
        link = "https://github.com/example/course"
        p.fill("#skillsLink", link)
        p.press("#skillsLink", "Enter")
        self.assertEqual(p.evaluate("calls.slice(-3)"), [["0", "file", ""], ["0", "folder", ""], ["0", "github", link]])
        self.assertEqual(p.inner_text("#skillSource"), link)
        self.assertIn("<img", p.input_value("#skillText"))
        self.assertEqual(p.locator("#skillsDialog img").count(), 0)
        for width, height in ((960, 620), (1440, 830), (420, 750)):
            p.set_viewport_size(dict(width=width, height=height))
            self.assertTrue(p.locator("#skillsBody").evaluate("el => el.scrollWidth <= el.clientWidth"))
        p.fill("#skillText", "修改后再安装")
        p.click("#skillSave")
        self.assertEqual(p.evaluate("calls.at(-1)[2].token"), "preview-github")
        self.assertEqual(p.evaluate("calls.at(-1)[2].text"), "修改后再安装")
        p.evaluate("window.delayed=true")
        p.click("#skillsFolder")
        self.assertTrue(p.is_disabled("#skillsCreate"))
        p.evaluate("homework.disconnect(); window.finish()")
        self.assertFalse(p.is_visible("#skillsDialog"))
        self.assertEqual(p.inner_text("#skillsList"), "")
        self.assertEqual(p.input_value("#skillText"), "")
