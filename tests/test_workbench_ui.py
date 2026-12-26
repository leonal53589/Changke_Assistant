"""Opt in with CHANGKE_TEST_UI=1. No account, network, disk downloads or inference."""
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

import homework_engines
import homework_usage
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
        for name in ("deepseek", "gemini", "antigravity"):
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
            page.click("input[name=engine][value=antigravity]")
            self.assertTrue(page.is_hidden("#providerKeyPanel"))
            self.assertTrue(page.is_visible("#engineDetect"))
            self.assertIn("agy", page.inner_text("#engineGuide"))
            page.select_option("#codexModel", "gemini-helium")
            page.select_option("#codexEffort", "high")
            self.assertTrue(page.is_disabled("#engineTest"))
            page.click("#codexSave")
            self.assertTrue(page.is_enabled("#engineTest"))
            self.assertIn("gemini-helium", page.inner_text("#codexCurrent"))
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
                ["engine_antigravity", "", ""], ["antigravity_settings", "gemini-helium", "high"],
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

    def test_student_materials_models_revisions_and_delivery(self):
        from playwright.sync_api import sync_playwright

        task = dict(id="1-1", course="数据分析", title="实验四 · 样本分布", due_at="2027-01-02 20:00",
                    version="v1", kind="homework", description="分析样本分布，将图表写入报告。",
                    status="generated", message="", folder="work", preview="分析报告", checks=[],
                    materials=["资料/要求.pdf"], personal=["个人材料/id/工程/统计.py"],
                    files=["交付/id/报告.docx", "交付/id/结果.png"], course_policy="inherit",
                    analysis=dict(steps=["计算均值", "绘制直方图"], formats=["DOCX"], missing=["缺少数据集"],
                                  artifacts=["结果.png"]),
                    runs=[dict(source="codex", kind="command", command="python -V", exit_code=0),
                          dict(source="python", kind="experiment", command="python run.py", exit_code=0,
                               verified=False, output="mean=2.5", trials=[
                                   dict(label="原始样本", passed=True),
                                   dict(label="替换数据", passed=False, detail="期望 7，得到 2.5 <b>固定输出</b>",
                                        sha256="a"*64)]),
                          dict(source="python", kind="experiment", command="python run.py", exit_code=0,
                               verified=True, output="mean=2.5\n<b>output</b>", at="2027-01-01 12:00",
                               trials=[dict(label="原始样本", passed=True), dict(label="替换数据", passed=True)])])
        tasks = [task, dict(task, id="1-2", title="统计结果", status="ready", runs=[], files=[], preview="")]
        enrich(tasks, parse_due("2027-01-01 09:00"))
        fixture = dict(tasks=tasks, today="2027-01-01", engine="gemini", ai_ready=True, live=False, busy=False,
                       gemini_ready=True, gemini_model="model-a", gemini_models=[dict(id="model-a")],
                       codex_ready=True, codex_models=[dict(id="model-b", efforts=["medium", "high"])])
        mock = """
        window.calls = [];
        const task = data.tasks[0], image = "data:image/png;base64," +
          "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
        window.pywebview = {api:{
          get_initial_state: async () => ({is_logged_in:true, user_name:"示例",
            courses:[{course_id:1, name:"数据分析", semester:"第一学期"}]}),
          homework_state: async () => JSON.parse(JSON.stringify(data)),
          homework_action: async (action,id,version,feedback) => {
            calls.push([action,id,version,feedback]);
            if (action === "task_ai") {
              task.ai_override = JSON.parse(feedback);
              task.effective_ai = {...task.ai_override, ready:true, label:"model-b · high"};
              task.version = "v2";
            }
            if (action === "course_policy" || action === "auto_generate_off") {
              const policy = action === "auto_generate_off" ? "manual" : feedback;
              data.course_policies = {"1":policy};
              data.tasks.forEach(t => t.course_policy = policy);
            }
            if (action === "select_final") {
              task.finalized = true;
              task.files_changed = false;
              task.files = JSON.parse(feedback).map(i => task.files[i]);
              task.version = "v3";
            }
            return {success:true};
          },
          homework_import: async (...args) => {calls.push(["import",...args]); return {success:true}},
          homework_preview: async (id,version,group,i,page) => {
            if (group === "personal") return {success:true,kind:"text",text:"<img onerror=x>"};
            if (group === "materials") return {success:true,kind:"pdf",page,pages:2,image};
            if (i === 1) return {success:true,kind:"image",image};
            return {success:true,kind:"docx",blocks:[
              {kind:"text",text:"统计分析"},{kind:"image",image},{kind:"table",rows:[["<b>均值</b>","2.5"]]}]};
          }
        }};
        """
        with sync_playwright() as pw:
            chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("msedge")
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
            page = browser.new_page(offline=True, viewport=dict(width=960, height=620))
            page.set_default_timeout(4000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("window.data=" + json.dumps(fixture) + ";" + mock)
            page.goto((Path(__file__).resolve().parents[1] / "gui/index.html").as_uri())
            page.wait_for_selector("#agendaRows .agenda-item")
            page.locator(".agenda-item").first.click()
            page.click("[data-section=requirements]")
            self.assertIn("缺少数据集", page.inner_text("#taskAnalysis"))
            self.assertIn("绘制直方图", page.inner_text("#taskAnalysis"))
            self.assertTrue(page.evaluate("""['#taskSections','.task-choices','#taskContent','#taskActions']
                .every(id => document.querySelector(id).scrollWidth <= document.querySelector(id).clientWidth)"""))
            page.click(".missing-box button")
            self.assertIn("工程/统计.py", page.inner_text("#personalFiles"))
            self.assertIn("跳过", page.inner_text("#personalHint"))
            page.click("#addPersonal")
            page.click("#addProject")
            page.click(".remove-personal")
            page.click("#workApply")
            self.assertEqual(page.evaluate("calls"), [
                ["import", "1-1", "v1", "personal"], ["import", "1-1", "v1", "project"],
                ["remove_personal", "1-1", "v1", "0"]])
            page.click("#personalFiles .file-view")
            self.assertEqual(page.inner_text(".file-page pre"), "<img onerror=x>")
            self.assertFalse(page.locator(".file-page img").count())
            page.click("#workDismiss")
            page.click("#taskInputs .file-view")
            page.click(".preview-tools button:text('下一页')")
            self.assertIn("2 / 2", page.inner_text(".preview-tools"))
            page.click("[aria-label=放大预览]")
            self.assertIn("120%", page.inner_text(".preview-tools"))
            page.click("#workDismiss")
            page.click("[data-section=runs]")
            self.assertIn("mean=2.5", page.inner_text(".run-entry[open]"))
            self.assertFalse(page.locator(".run-entry pre b").count())
            self.assertIn("独立验证 · 2 / 2 通过", page.inner_text(".run-entry[open] .lab-trials"))
            failed = page.locator(".run-entry").filter(has=page.locator(".trial-fail"))
            failed.locator("summary").click()
            self.assertIn("退出码 0", failed.inner_text())
            self.assertIn("独立验证 · 1 / 2 通过", failed.inner_text())
            self.assertIn("通过 · 原始样本", failed.locator(".trial-ok").inner_text())
            self.assertIn("未通过 · 替换数据", failed.locator(".trial-fail").inner_text())
            self.assertIn("期望 7，得到 2.5 <b>固定输出</b>", failed.locator(".trial-fail").inner_text())
            self.assertFalse(failed.locator(".trial-fail b").count())
            self.assertIn("a"*64, failed.locator(".trial-fail").get_attribute("title"))
            page.click(".result-links button")
            self.assertTrue(page.get_attribute(".file-page img", "src").startswith("data:image/png;"))
            page.click("#workDismiss")
            page.click("[data-section=files]")
            page.locator("#taskOutputs .file-view").first.click()
            self.assertIn("<b>均值</b>", page.inner_text(".file-page table"))
            self.assertFalse(page.locator(".file-page b").count())
            page.click("#workDismiss")
            page.click("#taskBatch")
            self.assertTrue(page.is_disabled("#manageBody input"))
            self.assertTrue(page.is_disabled("#manageApply"))
            page.click("#manage .shell-footer [data-close]")

            page.click("#taskEdit")
            self.assertTrue(page.is_disabled("#taskGenerate"))  # Gemini cannot read the selected PNG
            page.click("#revisionFiles")
            page.locator("#workBody input").last.uncheck()
            page.click("#workApply")
            self.assertTrue(page.is_enabled("#taskGenerate"))
            page.fill("#taskFeedback", "修正均值")
            page.click("#taskGenerate")
            self.assertEqual(page.evaluate("calls.at(-1).slice(0,3)"), ["revise", "1-1", "v1"])
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"),
                             dict(indices=[0], feedback="修正均值", transcribed=False))
            page.click("#taskAI")
            page.select_option("#overrideEngine", "codex")
            page.select_option("#overrideModel", "model-b")
            page.select_option("#overrideEffort", "high")
            page.click("#workApply")
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"),
                             dict(engine="codex", model="model-b", effort="high"))
            self.assertIn("model-b", page.inner_text("#taskAI"))
            self.assertEqual(page.evaluate("data.engine"), "gemini")
            page.click("#coursePolicy")
            page.check("input[name=course-policy][value=auto]")
            self.assertIn("可能产生费用", page.inner_text("#workBody"))
            page.click("#workApply")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["course_policy", "1-1", "v2", "auto"])
            page.click("#engineOpen")
            page.click("#courseToggle")
            self.assertEqual(page.locator("#courseRows button").count(), 1)
            self.assertEqual(page.inner_text("#courseRows button"), "自动生成")
            page.click("#courseRows button")
            self.assertTrue(page.is_checked("input[name=course-policy][value=auto]"))
            page.click("#workDismiss")
            page.click("#pauseCourses")
            self.assertEqual(page.evaluate("calls.at(-1)[0]"), "auto_generate_off")
            self.assertEqual(page.inner_text("#courseRows button"), "仅手动")
            page.click("#engineClose")

            page.evaluate("data.live = data.tasks[0].files_changed = true")
            page.click("#checkReceipt")
            self.assertTrue(page.is_hidden("#taskSubmit"))
            page.click("[data-section=runs]")
            self.assertIn("原版记录", page.inner_text("#taskRuns"))
            self.assertFalse(page.locator("#taskRuns .complete").count())
            page.click("#reviewFiles")
            self.assertTrue(page.is_visible("#taskFiles"))

            page.click("#chooseFinal")
            checks = page.locator("#workBody input")
            checks.last.uncheck()
            checks.first.uncheck()
            self.assertTrue(page.is_disabled("#workApply"))
            checks.first.check()
            page.click("#workApply")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["select_final", "1-1", "v2", "[0]"])
            self.assertEqual(page.inner_text("#outputHeading"), "最终清单")
            page.click("#addFinal")
            page.click("#workApply")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["import", "1-1", "v3", "final"])
            self.assertFalse(page.evaluate('calls.some(c => c[0] === "submit")'))
            self.assertFalse(errors)
            browser.close()

    def test_lab_diagnostics_usage_and_task_model(self):
        from playwright.sync_api import sync_playwright

        task = dict(id="1-1", course="数据分析", title="实验一", due_at="2027-01-02 20:00",
                    version="v1", kind="homework", description="计算样本均值", status="ready",
                    message="", folder="work", preview="", checks=[], materials=[], files=[])
        tasks = [task, dict(task, id="1-2", title="实验二")]
        enrich(tasks, parse_due("2027-01-01 09:00"))
        fixture = dict(tasks=tasks, today="2027-01-01", engine="gemini", ai_ready=True, live=False, busy=False,
                       gemini_ready=True, gemini_model="model-a", gemini_models=[dict(id="model-a")],
                       antigravity_ready=True, antigravity_model="gemini-helium",
                       antigravity_models=homework_engines.catalog("antigravity")[0],
                       lab=dict(linux=True, image="", repairs=0))
        mock = """
        window.calls = [];
        window.pywebview = {api:{
          get_initial_state: async () => ({is_logged_in:true, user_name:"示例",
            courses:[{course_id:1, name:"数据分析", semester:"第一学期"}]}),
          homework_state: async () => JSON.parse(JSON.stringify(data)),
          homework_action: async (action,id,version,feedback) => {
            calls.push([action,id,version,feedback]);
            const opts = feedback && JSON.parse(feedback);
            if (action === "usage_price") data.usage = await window.priceFixture(feedback);
            if (action === "lab_check") {
              data.lab.diagnostics = {image:opts.image,ready:false,missing:["numpy"],
                message:"未通过 <i>导入检测</i>",versions:{python:"3.12.7"}};
            }
            if (action === "lab_prepare") {
              const image = opts.image || "changke-student-lab:1.7";
              data.lab = {...data.lab,...opts,image,enabled:true,ready:true,
                diagnostics:{image,ready:true,message:"已通过检查",packages:["numpy","pandas"]}};
            }
            if (action === "task_ai") {
              data.tasks[0].ai_override = opts;
              data.tasks[0].effective_ai = {...opts,ready:true,label:opts.model + " · " + opts.effort};
            }
            return {success:true};
          }
        }};
        """
        with TemporaryDirectory() as tmp, sync_playwright() as pw:
            # Use the real ledger on isolated synthetic counters, never invoke a provider.
            root = Path(tmp).resolve()
            with homework_usage.track(root, "1-1"), homework_usage.request("gemini", "model-a") as meter:
                meter.report(100_000, 20_000)
            with homework_usage.track(root, "probe"), homework_usage.request("antigravity", "gemini-helium"):
                pass
            fixture["usage"] = homework_usage.summary(root)
            chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("msedge")
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
            page = browser.new_page(offline=True, viewport=dict(width=960, height=620))
            page.set_default_timeout(4000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.expose_function("priceFixture", lambda raw: homework_usage.set_price(root, **json.loads(raw)))
            page.add_init_script("window.data=" + json.dumps(fixture) + ";" + mock)
            page.goto((Path(__file__).resolve().parents[1] / "gui/index.html").as_uri())
            page.locator("#agendaRows .agenda-item").first.click()
            page.click("[data-section=runs]")
            self.assertIn("1 次 · 暂无单价", page.inner_text(".task-usage"))
            page.click("#engineOpen")
            page.click("#usageSettings summary")
            self.assertIn("输入 100,000 / 输出 20,000 Token", page.inner_text("#usageSummary"))
            self.assertIn("1 次用量未知", page.inner_text("#usageSummary"))
            self.assertIn("1 次连接测试", page.inner_text("#usageSummary"))
            agy = page.locator("#usageRows .usage-entry").filter(has_text="Antigravity CLI")
            self.assertIn("用量未知", agy.inner_text())
            self.assertNotIn("¥", agy.inner_text())
            page.select_option("#usageEngine", "antigravity")
            self.assertEqual(page.input_value("#usageModel"), "gemini-helium")
            page.select_option("#usageEngine", "gemini")
            page.fill("#usageInputPrice", "-1")
            page.fill("#usageOutputPrice", "4")
            self.assertTrue(page.is_disabled("#usageSave"))
            page.fill("#usageInputPrice", "2")
            page.click("#usageSave")
            page.wait_for_selector('#usageStatus:has-text("部分估算 ¥0.28")')
            self.assertEqual(page.evaluate("calls.at(-1).slice(0,3)"), ["usage_price", "", ""])
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"),
                             dict(engine="gemini", model="model-a", input_price="2", output_price="4"))
            self.assertTrue(page.is_disabled("#usageSave"))
            self.assertIn("估算 ¥0.28", page.inner_text(".task-usage"))
            self.assertNotIn("未知", page.inner_text(".task-usage"))
            self.assertIn("用量未知", agy.inner_text())
            page.fill("#usageInputPrice", "3.5")
            page.click("#labPanel summary")
            page.fill("#labImage", "python:3.12-slim")
            page.select_option("#labRepairs", "2")
            page.click("#labInspect")
            self.assertEqual(page.evaluate("calls.at(-1)[0]"), "lab_check")
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"), dict(image="python:3.12-slim", repairs=2))
            self.assertIn("缺少 numpy", page.inner_text("#labReport.lab-warning"))
            self.assertIn("python 3.12.7", page.inner_text("#labReport"))
            self.assertFalse(page.locator("#labReport i").count())
            self.assertEqual(page.evaluate("data.lab.image"), "")
            self.assertEqual(page.input_value("#usageInputPrice"), "3.5")  # unrelated refresh preserves drafts
            page.click("#labLocal")
            self.assertEqual(page.evaluate("calls.at(-1)[0]"), "lab_prepare")
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"), dict(image="local-python", repairs=2))
            self.assertEqual(page.input_value("#labImage"), "local-python")
            page.click("#labBuild")
            self.assertEqual(page.evaluate("calls.at(-1)[0]"), "lab_prepare")
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"), dict(image="", repairs=2))
            self.assertIn("环境可用", page.inner_text("#labReport"))
            self.assertIn("已安装 numpy、pandas", page.inner_text("#labReport"))
            self.assertFalse(page.locator("#labReport.lab-warning").count())
            self.assertIn("最多修复 2 次", page.inner_text("#labStatus"))
            self.assertTrue(page.is_disabled("#saveLab"))
            self.assertTrue(page.evaluate("""['#usageSettings','#labPanel'].every(
                selector=>{const el=document.querySelector(selector);return el.scrollWidth<=el.clientWidth})"""))
            page.click("#usageClear")
            page.wait_for_selector('#usageStatus:has-text("暂无单价")')
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"),
                             dict(engine="gemini", model="model-a", input_price="", output_price=""))
            self.assertTrue(page.is_disabled("#usageClear"))
            self.assertEqual(page.input_value("#usageInputPrice"), "")
            self.assertEqual(homework_usage.summary(root)["input_tokens"], 100_000)
            page.click("#engineClose")
            page.click("#taskAI")
            page.select_option("#overrideEngine", "antigravity")
            page.select_option("#overrideModel", "gemini-4-hydrogen")
            page.select_option("#overrideEffort", "xhigh")
            page.click("#workApply")
            self.assertEqual(page.evaluate("calls.at(-1).slice(0,3)"), ["task_ai", "1-1", "v1"])
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"),
                             dict(engine="antigravity", model="gemini-4-hydrogen", effort="xhigh"))
            self.assertEqual(page.evaluate("data.engine"), "gemini")
            page.locator(".task-row").last.click()
            page.click("[data-section=runs]")
            self.assertFalse(page.locator(".task-usage").count())
            self.assertFalse(page.evaluate('calls.some(c => c[0] === "submit")'))
            self.assertFalse(errors)
            browser.close()

    def test_queue_recovery_and_optional_capabilities(self):
        from playwright.sync_api import sync_playwright

        task = dict(id="1-1", course="数据分析", title="样本分布实验", due_at="2027-01-02 20:00",
                    version="v1", kind="homework", description="根据采样结果绘制直方图。",
                    status="ready", message="", folder="work", preview="", checks=[], materials=[], files=[],
                    effective_ai=dict(engine="gemini", ready=True, label="Gemini · model-a", vision="text"))
        tasks = [task, dict(task, id="1-2", title="读图与分析", has_images=True),
                 dict(task, id="1-3", title="含个人材料", personal=["个人材料/id/样本.csv"])]
        enrich(tasks, parse_due("2027-01-01 09:00"))
        fixture = dict(tasks=tasks, today="2027-01-01", engine="gemini", ai_ready=True, busy=True,
                       gemini_ready=True, gemini_model="model-a", gemini_models=[dict(id="model-a")],
                       api_ready=False, api_available=True, live=True, running_id="1-2", accept_queue=True,
                       smart_routing=False, route_engines=[], vision={}, jobs=[])
        mock = """
        window.calls = [];
        window.pywebview = {api:{
          get_initial_state: async () => ({is_logged_in:true, user_name:"示例",
            courses:[{course_id:1, name:"数据分析", semester:"第一学期"}]}),
          homework_state: async () => JSON.parse(JSON.stringify(data)),
          homework_action: async (action,id,version,feedback) => {
            calls.push([action,id,version,feedback]);
            if (action === "enqueue") data.jobs = [{id,status:"queued",stage:"等待开始",label:"Gemini · model-a"}];
            if (action === "dequeue") data.jobs = [];
            if (action === "engine_api") {data.engine = "api"; data.ai_ready = false}
            if (action === "api_settings") Object.assign(data, {api_ready:true,ai_ready:true,
                api_custom_model:id,api_model:id,api_effort:version});
            if (action === "routing") {
              const opts = JSON.parse(feedback);
              data.smart_routing = opts.enabled;
              data.route_engines = opts.engines;
              // The default provider may be unavailable while a permitted one is ready.
              data.engine = "codex";
              data.ai_ready = false;
              data.route_ready = opts.engines.includes("gemini");
            }
            if (action === "vision") {
              data.vision = JSON.parse(feedback);
              data.tasks[1].effective_ai.vision = data.vision.gemini ? "native" : "text";
            }
            if (action === "lab_config") {
              const opts = JSON.parse(feedback);
              data.lab = {...opts, enabled:!!opts.image, ready:!!opts.image};
            }
            return {success:true};
          }
        }};
        """
        with sync_playwright() as pw:
            chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("msedge")
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
            page = browser.new_page(offline=True, viewport=dict(width=960, height=620))
            page.set_default_timeout(4000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("window.data=" + json.dumps(fixture) + ";" + mock)
            page.goto((Path(__file__).resolve().parents[1] / "gui/index.html").as_uri())
            page.wait_for_selector("#agendaRows .agenda-item")
            page.locator(".agenda-item").first.click()
            self.assertTrue(page.is_disabled("#taskGenerate"))
            page.click("#enqueueTask")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["enqueue", "1-1", "v1", ""])
            self.assertEqual(page.inner_text("#queueCount"), "1")
            self.assertTrue(page.is_hidden("#enqueueTask"))
            page.click("#queueOpen")
            self.assertIn("排队中", page.inner_text("#queueRows"))
            page.click('#queueRows button:has-text("移出队列")')
            page.click("#workApply")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["dequeue", "1-1", "v1", ""])
            page.locator(".task-row").last.click()
            self.assertTrue(page.is_hidden("#enqueueTask"))

            # Reconnect with a persisted run whose report stage didn't finish.
            page.evaluate("""() => {
              homework.disconnect();
              data.busy = false;
              data.running_id = "";
              data.jobs = [{id:"1-1",status:"paused",stage:"撰写报告",attempt:2,resumable:true,can_reuse:true,
                engine:"api",label:"model-original",message:"<img onerror=x>",inputs:[{source:"压缩包",size:120,name:"a.csv"}],
                runs:[{kind:"experiment",output:"mean=2.5",exit_code:0,verified:true}]}];
              homework.connect(true)
            }""")
            page.wait_for_selector("#agendaRows .agenda-item")
            page.locator(".agenda-item").first.click()
            self.assertIn("撰写报告", page.inner_text("#jobStatus"))
            self.assertFalse(page.locator("#jobStatus img").count())
            page.click("[data-section=runs]")
            self.assertIn("120 字节", page.inner_text(".lab-inputs"))
            self.assertIn("mean=2.5", page.inner_text("#taskRuns"))
            page.click('#jobStatus button:has-text("复用实验结果")')
            self.assertIn("兼容 API · model-original", page.inner_text("#workBody"))
            page.fill("#workBody textarea", "说明误差")
            page.click("#workApply")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["reuse", "1-1", "v1", "说明误差"])
            page.click("#queueOpen")
            page.click('#queueRows button:has-text("从断点继续")')
            self.assertIn("可能产生费用", page.inner_text("#workHint"))
            page.click("#workApply")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["resume", "1-1", "v1", ""])
            page.locator(".task-row").nth(1).click()
            self.assertTrue(page.is_disabled("#taskGenerate"))
            page.click("#engineOpen")
            page.click("#routingPanel summary")
            self.assertFalse(page.is_checked("#smartRouting"))
            page.check("#smartRouting")
            self.assertTrue(page.is_disabled("#saveRouting"))
            page.check("#routeEngines input[value=gemini]")
            page.click("#saveRouting")
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"), dict(enabled=True, engines=["gemini"]))
            self.assertTrue(page.is_enabled("#autoGenerate"))
            self.assertTrue(page.is_disabled("#engineTest"))
            page.click("#visionPanel summary")
            page.check("#visionGemini")
            page.check("#visionOcr")
            page.click("#saveVision")
            self.assertEqual(page.evaluate("data.vision"), dict(gemini=True, api=False, ocr=True))
            page.click("#labPanel summary")
            page.select_option("#labRepairs", "1")
            page.click("#saveLab")
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"), dict(image="", repairs=1))
            page.fill("#labImage", "python:3.12-slim")
            page.select_option("#labRepairs", "2")
            page.click("#saveLab")
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"), dict(image="python:3.12-slim", repairs=2))
            page.click("input[value=api][name=engine]")
            page.fill("#apiModel", "model-b")
            page.select_option("#codexEffort", "xhigh")
            page.click("#codexSave")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["api_settings", "model-b", "xhigh", ""])
            page.click("#engineClose")
            self.assertTrue(page.is_enabled("#taskGenerate"))
            page.click("#taskAI")
            page.select_option("#overrideEngine", "api")
            page.fill("#overrideApiModel", "model-c")
            page.select_option("#overrideEffort", "low")
            page.click("#workApply")
            self.assertEqual(page.evaluate("JSON.parse(calls.at(-1)[3])"), dict(engine="api", model="model-c", effort="low"))
            page.click("#taskEdit")
            page.check("#confirmTranscript")
            self.assertTrue(page.is_disabled("#taskGenerate"))
            page.fill("#taskFeedback", "题图给出三个数字")
            page.click("#taskGenerate")
            self.assertEqual(page.evaluate("calls.at(-1)"), ["generate_text", "1-2", "v1", "题图给出三个数字"])
            self.assertTrue(page.evaluate("""['#taskBoard .page-heading','.task-buttons','#taskContent'].every(
                selector=>{const el=document.querySelector(selector);return el.scrollWidth<=el.clientWidth})"""))
            self.assertFalse(page.evaluate('calls.some(c => c[0] === "submit")'))
            self.assertFalse(errors)
            browser.close()
