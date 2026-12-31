"""Offline browser interactions for anchored report suggestions. All RPCs are test doubles."""
import json
import os
from pathlib import Path
import shutil
import unittest

from dashboard import enrich, parse_due


REPORT = """实验四  电量数据清洗与分析

一、实验目的
通过清理各站点的日用电量，计算实际电量与总费用，了解缺失读数对统计结果的影响。

二、数据处理
原始记录共 10 条。先清理空值与负值，再按日期和站点合并重复记录。处理后剩余 6 条有效记录。

三、结果分析
🧪 实验记录显示，本次清洗效果很好，复验结果正确。
三天的用电量依次为 24.5、30 和 15.5 千瓦时，总电量为 70 千瓦时。按每千瓦时 0.62 元计费，电费为 43.40 元。

四、讨论
综合来看，本次清洗效果很好，复验结果正确。"""
MOCK = """
window.calls = [];
const docs = [{index:0,member:'',name:'电量分析报告.docx'}, {index:1,member:'正文.md',name:'实验.zip / 正文.md'}];
window.pywebview = {api:{
    get_initial_state: async () => ({is_logged_in:true, user_name:"示例", download_dir:"example",
        courses:[{course_id:1, name:"测试课程", semester:"第一学期"}]}),
    homework_state: async () => JSON.parse(JSON.stringify(data)),
    homework_annotation_document: async (id, version, index, member) => ({
        success:true, documents:docs, ...docs[Math.max(0, index)], text:report,
    digest:'digest-'+Math.max(0,index), model:'DeepSeek API · Flash · high', ready:true}),
    homework_suggest: async (id,version,payload) => {
        calls.push(JSON.parse(payload));
        if (window.pause) return new Promise(r => {window.cancel = () => r({success:false,error:'请求已取消'})});
        if (window.error) return {success:false,error:'服务不可用'};
        return {success:true,token:'proposal',edits:[{id:2,replacement:''},
            {id:1,replacement:'汇总结果与三组独立复验一致'}]};
    },
    homework_action: async name => {
        if (name === 'cancel') window.cancel();
        return {success:true};
    },
    homework_accept_annotations: async (...args) => {
        calls.push(args);
        data.tasks[0].version = 'new-version';
        return {success:true};
    },
    homework_preview: async () => ({success:true, kind:'docx', blocks:[{kind:'p',text:report}]})
}};
"""


def select(page, quote, *, first=False, root="#annotationText"):
    """Set a real DOM range even when a previous highlight splits the text nodes."""
    page.locator(root).evaluate("""(el, [quote, first]) => {
        const i = first ? el.textContent.indexOf(quote) : el.textContent.lastIndexOf(quote);
        if (i < 0) throw Error(quote);
        const nodes = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        const range = document.createRange();
        let at = 0;
        while (nodes.nextNode()) {
            const node = nodes.currentNode;
            if (at <= i && i < at + node.length) range.setStart(node,i-at);
            if (at < i + quote.length && i + quote.length <= at + node.length)
                range.setEnd(node,i + quote.length-at);
            at += node.length;
        }
        window.getSelection().removeAllRanges();
        window.getSelection().addRange(range);
    }""", [quote, first])


@unittest.skipUnless(os.getenv("CHANGKE_TEST_UI") == "1", "需本机 Chromium 执行离线界面测试")
class AnnotationUI(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        data = dict(tasks=[dict(id="1-2", course="数据科学导论", title="电量数据清洗", due_at="2027-01-02 20:00",
                                kind="homework", description="只读", status="generated", message="", preview=REPORT,
                                materials=[], files=["电量分析报告.docx", "实验.zip"], checks=[], version="abc",
                                can_generate=True, folder="", updated_at="")],
                    last_sync="", today="2027-01-01", auto=False, live=False, busy=False, engine="deepseek", ai_ready=True)
        enrich(data["tasks"], parse_due("2027-01-01 09:00"))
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
        page.add_init_script("window.data=" + json.dumps(data) + ";window.report=" + json.dumps(REPORT) + ";" + MOCK)
        page.goto((Path(__file__).resolve().parents[1] / "gui/index.html").as_uri())
        page.locator(".agenda-item").first.click()
        page.wait_for_selector("#annotationOpen")

    def test_select_batch_review_and_save(self):
        page = self.page
        select(page, "清洗效果很好", root="#taskPreview")
        page.click("#annotationPopup")
        page.fill("#annotationList textarea", "改为通过复验的具体结果")
        self.assertTrue(page.is_enabled("#annotationSend"))
        select(page, "效果很好")
        page.click("#annotationAdd")
        self.assertIn("重叠", page.inner_text("#annotationStatus"))
        select(page, "，复验结果正确", first=True)
        page.click("#annotationPopup")
        self.assertEqual(page.locator("#annotationText mark").count(), 2)
        page.locator("#annotationList textarea").last.fill("删除")
        for width, height in ((960, 620), (1440, 830), (610, 750)):
            page.set_viewport_size(dict(width=width, height=height))
            self.assertTrue(page.locator("#annotationDialog").evaluate(
                "el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight"))
        page.click("#annotationSend")
        page.wait_for_selector("#annotationAccept")
        self.assertEqual(page.inner_text(".annotation-delete"), "删除选中的文字")
        self.assertEqual(page.inner_text(".annotation-after"), "汇总结果与三组独立复验一致")
        sent, = page.evaluate("calls")
        self.assertEqual(sent["comments"][0]["start"], REPORT.rindex("清洗效果很好"))
        self.assertEqual(sent["comments"][1]["start"], REPORT.index("，复验结果正确"))
        self.assertNotIn("text", sent)
        page.locator(".annotation-card input").last.uncheck()
        page.click("#annotationClose")
        page.click("#annotationOpen")
        page.wait_for_selector("#annotationAccept")
        self.assertFalse(page.locator(".annotation-card input").last.is_checked())
        page.click("#annotationAccept")
        page.wait_for_selector("#annotationDialog", state="hidden")
        self.assertEqual(page.evaluate("calls[1]"), ["1-2", "abc", "proposal", [1]])

    def test_drafts_retry_and_account_isolation(self):
        page = self.page
        page.click("[data-section=files]")
        page.locator("#taskOutputs .file-view").first.click()
        select(page, "综合来看", root="#workBody .file-page")
        page.click(".preview-tools .annotate")
        page.fill("#annotationList textarea", "<b>删除</b>")
        page.select_option("#annotationFile", "1")
        page.wait_for_selector(".annotation-empty")
        page.click("#annotationClose")
        page.locator("#taskOutputs .annotate").first.click()
        page.wait_for_selector("#annotationList textarea")
        self.assertEqual(page.input_value("#annotationList textarea"), "<b>删除</b>")
        page.evaluate("window.pause=true")
        page.click("#annotationSend")
        page.click("#annotationCancel")
        page.wait_for_selector("#annotationSend:enabled")
        self.assertIn("已取消", page.inner_text("#annotationStatus"))
        self.assertEqual(page.input_value("#annotationList textarea"), "<b>删除</b>")
        page.evaluate("window.pause=false;window.error=true")
        page.click("#annotationSend")
        page.wait_for_selector("#annotationSend:enabled")
        self.assertIn("服务不可用", page.inner_text("#annotationStatus"))
        self.assertEqual(page.input_value("#annotationList textarea"), "<b>删除</b>")
        page.locator("#annotationList button").last.click()
        self.assertTrue(page.is_disabled("#annotationSend"))
        select(page, "空值与负值")
        page.click("#annotationAdd")
        page.fill("#annotationList textarea", "保留空值")
        page.evaluate("homework.disconnect(); homework.connect(true)")
        page.locator(".agenda-item").first.click()
        page.wait_for_selector("#annotationOpen")
        page.click("#annotationOpen")
        page.wait_for_selector(".annotation-empty")
        self.assertFalse(page.locator("#annotationText mark").count())

    def test_unchanged_and_expired_suggestions_keep_instructions(self):
        page = self.page
        page.evaluate("""() => {
            pywebview.api.homework_suggest = async () => ({success:true, token:'stub', edits:[
                {id:1,replacement:'有效记录'}, {id:2,replacement:'<img src=x onerror=alert(1)>'}
            ]});
            pywebview.api.homework_accept_annotations = async () => ({success:false, expired:true});
        }""")
        page.click("#annotationOpen")
        page.wait_for_selector(".annotation-empty")
        for quote, instruction in [("有效记录", "保留统计术语"), ("本次清洗", "改用更具体的表述")]:
            select(page, quote)
            page.click("#annotationAdd")
            page.locator("#annotationList textarea").last.fill(instruction)
        page.click("#annotationSend")
        page.wait_for_selector("#annotationAccept")
        self.assertEqual(page.locator(".annotation-card input").count(), 1)
        self.assertIn("无需修改", page.inner_text("#annotationList"))
        self.assertFalse(page.locator("#annotationList img").count())
        page.click("#annotationAccept")
        page.wait_for_selector("#annotationSend:enabled")
        self.assertIn("已失效", page.inner_text("#annotationStatus"))
        self.assertEqual(page.locator("#annotationList textarea").last.input_value(), "改用更具体的表述")
