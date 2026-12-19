"""Per-assignment engine choices and opt-in course automation. Never contains credentials."""
from __future__ import annotations

import json

import homework_codex
import homework_engines
import homework_models


def course_key(task):
    return str(task.get("course_id") or task["id"].split("-", 1)[0])


def policy(state, task):
    return state.get("course_policies", {}).get(course_key(task), "inherit")


def pause_automatic(state):
    state["auto_generate"] = False
    for key, value in state.get("course_policies", {}).items():
        if value == "auto":
            state["course_policies"][key] = "manual"


def automatic(state, task):
    mode = policy(state, task)
    return (not task.get("personal") and state.get("engine") != "off"
            and (mode == "auto" or (mode == "inherit" and state.get("auto_generate") is True)))


def parse_options(value, maximum=40000):
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError("作业参数无效或内容过长。")
    try:
        settings = json.loads(value)
    except (ValueError, RecursionError):
        raise ValueError("无法读取作业设置。") from None
    if not isinstance(settings, dict):
        raise ValueError("作业设置格式无效。")
    return settings


def choice(value, catalog=None):
    if value == {}:
        return None
    if not isinstance(value, dict) or set(value) - {"engine", "model", "effort"}:
        raise ValueError("任务模型设置无效。")
    engine = value.get("engine")
    model, effort = value.get("model", ""), value.get("effort", "")
    if engine == "codex":
        model, effort = homework_models.validate(model, effort, catalog)
    elif engine in ("deepseek", "gemini"):
        model, effort = homework_engines.validate(engine, model, effort)
    elif engine != "api" or model != "" or effort != "":
        raise ValueError("请使用可用的引擎和模型。兼容 API 沿用已配置的模型。")
    return {"engine": engine, "model": model, "effort": effort}


def effective(task, settings):
    """Resolve against this desktop session, without falling back on a catalog or login failure."""
    value = task.get("ai_override")
    engine = settings["engine"]
    selected = dict(engine=engine, model=settings.get(engine + "_model", ""),
                    effort=settings.get(engine + "_effort", ""), ready=settings["ai_ready"],
                    label=settings["model"], error="")
    try:
        if value is not None:
            picked = choice(value, settings["codex_models"])
            if not picked:
                raise ValueError("请重新选择本任务的模型。")
            engine, model, effort = picked["engine"], picked["model"], picked["effort"]
            selected.update(picked, ready=settings[engine + "_ready"])
            if engine == "codex":
                selected["label"] = homework_codex.label(model, effort)
            elif engine == "api":
                selected.update(label=settings["api_model"], model=settings["api_model"])
            else:
                selected["label"] = homework_engines.label(engine, model, effort)
        if not selected["ready"]:
            if engine == "off":
                reason = "请先选择生成引擎。"
            elif engine == "api":
                reason = "请检查兼容 API 的地址和模型配置。"
            else:
                reason = settings[engine + ("_models_note" if settings[engine + "_ready"] else "_status")]
            selected["error"] = reason or "请检查 AI 设置。"
    except ValueError as exc:
        selected.update(ready=False, error=str(exc), label="请重新选择任务模型")
    return selected


def revision(value, count):
    data = parse_options(value)
    indexes = data.get("indices")
    feedback = data.get("feedback", "")
    transcribed = data.get("transcribed", False)
    if (set(data) - {"feedback", "indices", "transcribed"} or not isinstance(indexes, list)
            or len(indexes) > 32 or any(type(i) is not int or not 0 <= i < count for i in indexes)
            or len(set(indexes)) != len(indexes) or not isinstance(feedback, str)
            or not isinstance(transcribed, bool) or (transcribed and not feedback.strip())):
        raise ValueError("请选择当前版本的文件并检查修改说明。")
    return indexes, feedback.strip(), transcribed
