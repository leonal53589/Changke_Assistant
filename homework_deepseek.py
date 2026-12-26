"""DeepSeek's official chat endpoint. Keep credentials out of prompts and state files."""
from __future__ import annotations

import json
import os
import re

import requests

import homework_usage
from homework_models import EngineUnavailable

_URL = "https://api.deepseek.com/chat/completions"
_MODELS = (("deepseek-flash", "DeepSeek V4.1 Flash"), ("deepseek-v4-pro", "DeepSeek V4 Pro"))


def catalog():
    return [dict(id=slug, name=name, efforts=["none", "low", "high", "max"], default_effort="high")
            for slug, name in _MODELS], ""


def key(value: str | None = None) -> str:
    if value is None:
        value = os.getenv("CHANGKE_DEEPSEEK_KEY") or os.getenv("DEEPSEEK_API_KEY", "")
    if not isinstance(value, str) or (value.strip() and not re.fullmatch(r"[!-~]{8,512}", value.strip())):
        raise ValueError("请检查 DeepSeek API Key 格式。")
    return value.strip()


def ask(*, system: str, task: dict, model: str, effort: str, api_key=None, limit=16384) -> str:
    secret = key(api_key)
    if not secret:
        raise ValueError("请在生成设置中填写 DeepSeek API Key。")
    if model not in dict(_MODELS) or effort not in ("", "none", "low", "high", "max"):
        raise ValueError("DeepSeek 模型或推理强度无效，请重新选择。")
    payload = {
        "model": model, "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(task, ensure_ascii=False)},
        ],
        "thinking": {"type": "disabled" if effort == "none" else "enabled"},
        "response_format": {"type": "json_object"}, "max_tokens": limit,
    }
    if effort and effort != "none":
        payload["reasoning_effort"] = effort
    try:
        with requests.Session() as http, homework_usage.request("deepseek", model) as meter:
            http.trust_env = False
            r = http.post(_URL, json=payload, headers={"Authorization": "Bearer " + secret},
                          timeout=(15, 300), allow_redirects=False)
            packet = meter.response(r)
    except requests.RequestException:
        raise EngineUnavailable("无法连接 DeepSeek，请检查网络后重试。") from None
    if r.status_code != 200:
        reason = {400: "请检查模型与请求参数", 401: "密钥无效", 402: "余额不足",
                  403: "无权使用该模型", 422: "模型或参数不受支持", 429: "请求过于频繁"}.get(
                      r.status_code, "请检查网络和服务状态")
        error = EngineUnavailable if r.status_code in (401, 402, 403, 429) or r.status_code >= 500 else RuntimeError
        raise error(f"DeepSeek 请求失败（HTTP {r.status_code}），{reason}。")
    try:
        choice = packet["choices"][0]
        if choice.get("finish_reason") == "length":
            raise RuntimeError("DeepSeek 输出超长，请拆分任务或降低推理强度。")
        raw = choice["message"]["content"]
        if choice.get("finish_reason") != "stop" or not isinstance(raw, str) or not raw.strip() or secret in raw:
            raise ValueError
        return raw
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, RecursionError):
        raise RuntimeError("DeepSeek 未返回完整内容，请检查模型和请求。") from None
