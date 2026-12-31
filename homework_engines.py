"""Shared selection, invocation and end-to-end engine checks without LMS access."""
from __future__ import annotations

import re
import tempfile
import time
from functools import partial
from pathlib import Path

from docx import Document

import homework_ai
import homework_codex
import homework_deepseek
import homework_models

NAMES = {"deepseek": "DeepSeek API", "gemini": "Gemini CLI", "antigravity": "Antigravity CLI"}
ENGINES = ("api", "codex", *NAMES)
PROBE = dict(title="测量数据分析", course="连接测试", materials=[], context="",
             description="合成练习，仅生成一份名为 统计.docx 的简短中文报告，不要打包。"
                         "给出 2、5、8 的算术平均值和极差。分别写成 平均值=数字 和 极差=数字，"
                         "各占一行，数字用阿拉伯数字。再用一两句话分析数据，不要代码或图片。")


def catalog(engine):
    if engine == "deepseek":
        return homework_deepseek.catalog()
    if engine == "gemini":
        import homework_gemini
        return homework_gemini.catalog()
    if engine == "antigravity":
        import homework_antigravity
        return homework_antigravity.catalog()
    raise ValueError("请选择受支持的引擎。")


def validate(engine, model, effort):
    models, _ = catalog(engine)
    if not model:
        raise ValueError("请先选择模型。")
    return homework_models.validate(model, effort, models, provider=NAMES[engine])


def settings(engine, state):
    choices, _ = catalog(engine)
    if not choices:
        raise ValueError("没有可用的模型。")
    return validate(engine, state.get(engine + "_model", choices[0]["id"]), state.get(engine + "_effort", ""))


def label(engine, model, effort):
    choices, _ = catalog(engine)
    choice = next(c for c in choices if c["id"] == model)
    return " · ".join(filter(None, [NAMES[engine], model, effort or choice["default_effort"]]))


def has_images(materials, description=""):
    return (any(Path(p).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff")
                for p in materials)
            or any(marker in description for marker in ("[正文图片", "[图片，请", "[图片未开放")))


def check_images(engine, materials, description, transcribed, feedback):
    """Do not spend a text-only request when the requirements may be in a screenshot."""
    if engine != "codex" and has_images(materials, description) and not (transcribed and feedback.strip()):
        raise ValueError("当前引擎只读取文字，尚未调用模型。请核对并转录图片要求后再生成，或切换至 Codex 查看图片。")


def _asker(engine, model, effort, api_key, cancel, *, probe=False, images=()):
    """Bind one validated provider. The caller controls the prompt, output contract and stage."""
    if engine == "deepseek":
        return partial(homework_deepseek.ask, model=model, effort=effort, api_key=api_key,
                       limit=2048 if probe else 16384)
    if engine == "antigravity":
        import homework_antigravity
        if images:
            raise ValueError("Antigravity CLI 仅支持文本，请先使用本地 OCR 或转录。")
        return partial(homework_antigravity.ask, model=model, effort=effort, cancel=cancel)
    if engine == "gemini":
        import homework_gemini
        ask = partial(homework_gemini.ask, model=model, effort=effort, cancel=cancel, api_key=api_key)
        return partial(ask, images=images) if images else ask
    raise ValueError("请选择受支持的引擎。")


def annotate(*, engine, model, effort, system, task, api_key=None, cancel=None, progress=None) -> str:
    """One batch of text edits. No report-writing prompt, materials, lab, retry or fallback."""
    if cancel and cancel.is_set():
        raise homework_codex.Cancelled()
    if not isinstance(system, str) or not system.strip() or not isinstance(task, dict):
        raise ValueError("批注请求格式无效。")
    if engine == "codex":
        model, effort = homework_models.validate(model, effort)
        ask = partial(homework_codex.annotate, model=model, effort=effort, cancel=cancel)
    elif engine == "api":
        from homework_preferences import api_choice
        model, effort = api_choice(model, effort)
        ask = partial(homework_ai._chat, model=model, effort=effort)
    else:
        model, effort = validate(engine, model, effort)
        ask = _asker(engine, model, effort, api_key, cancel)
    if progress:
        progress("正在按批注修改选中的文字")
    if cancel and cancel.is_set():
        raise homework_codex.Cancelled()
    raw = ask(system=system, task=task)
    if cancel and cancel.is_set():
        raise homework_codex.Cancelled()
    return raw


def generate(*, engine, model, effort, api_key=None, cancel=None, progress=None, probe=False,
             transcribed=False, images=(), vision_covered=(), **args):
    model, effort = validate(engine, model, effort)
    check_images(engine, [p for p in args["materials"] if p not in vision_covered],
                 "" if vision_covered else args["description"], transcribed, args.get("feedback", ""))
    if transcribed:
        args["materials"] = [p for p in args["materials"] if not has_images([p])]
    ask = _asker(engine, model, effort, api_key, cancel, probe=probe, images=images)
    if progress:
        progress(label(engine, model, effort) + " 正在生成")
    start = time.monotonic()
    result = homework_ai.generate(**args, ask=ask, probe=probe, cancel=cancel)
    if cancel and cancel.is_set():
        raise homework_codex.Cancelled()
    result["checks"].insert(0, f"{NAMES[engine]} · 耗时 {round(time.monotonic()-start)} 秒")
    return result


def test_engine(engine, model="", effort="", *, api_key=None, cancel=None, progress=None, output=None):
    """Use the normal renderer and verify the document instead of just pinging an endpoint."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="changke-probe-") as temp:
        dest = Path(temp).resolve() / "report"
        dest.mkdir()
        args = dict(**PROBE, output=dest, probe=True)
        if engine == "codex":
            result = homework_codex.generate(**args, model=model, effort=effort, cancel=cancel, progress=progress)
            name = homework_codex.label(model, effort)
        elif engine == "api":
            result = homework_ai.generate(**args, model=model, effort=effort, cancel=cancel)
            name = model or homework_ai.ai_model()
        else:
            result = generate(**args, engine=engine, model=model, effort=effort, api_key=api_key,
                              cancel=cancel, progress=progress)
            name = label(engine, model, effort)
        if result["files"] != [dest / "统计.docx"]:
            raise ValueError("服务已响应，但未按任务要求生成指定 Word 文件。")
        doc = Document(result["files"][0])
        lines = [p.text.strip() for p in doc.paragraphs]
        for field, value in (("平均值", 5), ("极差", 6)):
            if not any(re.fullmatch(rf"{field}\s*[=＝]\s*{value}(?:\.0+)?[。.]?", s) for s in lines):
                raise ValueError("服务已响应，但统计报告的数值或格式不符。")
        if output:
            Path(output).write_bytes(result["files"][0].read_bytes())
        return f"{name} · Word 生成和数值核对通过（平均值 5，极差 6），用时 {time.monotonic()-start:.1f} 秒。"
