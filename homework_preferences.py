"""Per-assignment engine choices and opt-in course automation. Never contains credentials."""
from __future__ import annotations

import json
import os
import re

import homework_vision
import homework_lab
import homework_jobs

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


def api_choice(model="", effort=""):
    if (not isinstance(model, str) or (model and
            (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,127}", model)
             or ".." in model or "//" in model or re.match(r"(?i)^(sk-|gh[pousr]_|github_pat_|AIza)", model)))):
        raise ValueError("请填写有效的兼容 API 模型名称。")
    if effort not in ("", "minimal", "low", "medium", "high", "xhigh"):
        raise ValueError("请选择支持的推理强度。")
    return model, effort


CONFIG = {"routing", "lab_config", "vision"}


def configure(action, feedback):
    data = parse_options(feedback, 1024)
    if action == "lab_config" and set(data) == {"image", "repairs"}:
        return dict(lab_image=homework_lab.validate_image(data["image"]),
                    repairs=homework_jobs.repair_limit(data["repairs"]))
    if action == "vision" and set(data) == {"api", "gemini", "ocr"}:
        if all(type(v) is bool for v in data.values()):
            return dict(vision=data)
    if action == "routing" and set(data) == {"enabled", "engines"}:
        allowed = data["engines"]
        if (type(data["enabled"]) is bool and isinstance(allowed, list)
                and (allowed or not data["enabled"]) and all(e in homework_engines.ENGINES for e in allowed)
                and len(set(allowed)) == len(allowed)):
            return dict(smart_routing=data["enabled"], route_engines=allowed)
    raise ValueError("请检查工作流设置和允许使用的引擎。")


def visual_settings(state):
    settings = state.get("vision", {})
    return {k: settings.get(k, os.getenv(var) == "1") for k, var in
            (("api", "CHANGKE_AI_VISION"), ("gemini", "CHANGKE_GEMINI_VISION"), ("ocr", "CHANGKE_OCR"))}


def visual(engine, settings):
    vision = settings.get("vision", {})
    return homework_vision.mode(engine, native=vision.get(engine), ocr=vision.get("ocr"))


def routes(settings):
    if settings["engine"] == "off" or not settings.get("smart_routing"):
        return []
    allowed = []
    for engine in settings.get("route_engines", []):
        if (engine not in homework_engines.ENGINES or not settings.get(engine + "_ready")
                or engine == "codex" and not settings.get("codex_valid", True)):
            continue
        try:
            choice({"engine": engine, "model": settings.get(engine + "_model", ""),
                    "effort": settings.get(engine + "_effort", "")}, settings.get("codex_models"))
        except ValueError:
            continue
        allowed.append(engine)
    return allowed


def _route(task, settings):
    """Choose once, before reading private inputs. Never call a model to choose a model."""
    allowed = routes(settings)
    if not allowed:
        raise ValueError("允许使用的引擎均未就绪，请检查智能路由设置。")
    photos = task.get("has_images") or homework_engines.has_images(task.get("materials", []),
                                                                  task.get("description", ""))
    code = re.search(r"代码|编程|编译|程序|工程|python|c\+\+|数据分析|算法|debug|项目",
                     task.get("title", "") + " " + task.get("description", ""), re.I)
    def score(e):
        vision = {"native": 2, "ocr": 1, "text": 0}[visual(e, settings)] if photos else 0
        return vision, bool(code and e == "codex"), e == settings["engine"]
    chosen = max(allowed, key=score)
    reason = ("优先读取图片" if photos and visual(chosen, settings) != "text" else
              "优先处理工程代码" if code and chosen == "codex" else "使用已允许且就绪的引擎")
    return {k: settings.get(chosen + "_" + k, "") for k in ("model", "effort")} | {"engine": chosen}, reason


def choice(value, catalog=None):
    if value == {}:
        return None
    if not isinstance(value, dict) or set(value) - {"engine", "model", "effort"}:
        raise ValueError("任务模型设置无效。")
    engine = value.get("engine")
    model, effort = value.get("model", ""), value.get("effort", "")
    if engine == "codex":
        model, effort = homework_models.validate(model, effort, catalog)
    elif engine in homework_engines.NAMES:
        model, effort = homework_engines.validate(engine, model, effort)
    elif engine == "api":
        model, effort = api_choice(model, effort)
    else:
        raise ValueError("请使用可用的引擎和模型。")
    return {"engine": engine, "model": model, "effort": effort}


def effective(task, settings):
    """Resolve against this desktop session, without falling back on a catalog or login failure."""
    value = task.get("ai_override")
    engine = settings["engine"]
    selected = dict(engine=engine, model=settings.get(engine + "_model", ""),
                    effort=settings.get(engine + "_effort", ""), ready=settings["ai_ready"],
                    label=settings["model"], error="", reason="任务单独指定" if value else "沿用默认模型")
    try:
        if value is None and settings.get("smart_routing") and engine != "off":
            value, selected["reason"] = _route(task, settings)
        if value is not None:
            picked = choice(value, settings["codex_models"])
            if not picked:
                raise ValueError("请重新选择本任务的模型。")
            engine, model, effort = picked["engine"], picked["model"], picked["effort"]
            selected.update(picked, ready=settings[engine + "_ready"])
            if engine == "codex":
                selected["label"] = homework_codex.label(model, effort)
            elif engine == "api":
                model = model or settings["api_model"]
                selected.update(label=" · ".join(filter(None, [model, effort])), model=model,
                                ready=bool(model and settings.get("api_available", settings["api_ready"])))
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
    selected["vision"] = visual(engine, settings)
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
