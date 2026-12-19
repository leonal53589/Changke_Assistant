"""Discover user-selectable Codex models without starting a generation job."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile


_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"}
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*")


class EngineUnavailable(RuntimeError):
    """A provider-wide failure. Do not spend further calls on a batch."""


def validate(model: str, effort: str, models: list[dict] | None = None, *, provider="Codex") -> tuple[str, str]:
    """Validate saved settings offline, or require an exact catalog match on selection."""
    if not isinstance(model, str) or not isinstance(effort, str):
        raise ValueError(f"{provider} 模型和推理强度须为字符串。")
    if not model:
        if effort:
            raise ValueError(f"请先选择 {provider} 模型，再设置推理强度。")
        return "", ""
    if len(model) > 128 or not _SLUG.fullmatch(model) or ".." in model:
        raise ValueError(f"{provider} 模型名称无效。")
    effort = "medium" if effort == "mid" else effort
    if effort and effort not in _EFFORTS:
        raise ValueError(f"{provider} 推理强度无效。")
    if models is not None:
        choice = next((m for m in models if m["id"] == model), None)
        if choice is None:
            raise ValueError(f"模型不在当前 {provider} 列表中，请重新选择模型。")
        if effort and effort not in choice["efforts"]:
            raise ValueError("所选模型不支持该推理强度。")
    return model, effort


def settings(data: dict) -> tuple[str, str]:
    """Explicit empty options select CLI defaults, even if the shell specifies overrides."""
    return validate(data.get("codex_model", os.getenv("CHANGKE_CODEX_MODEL", "")),
                    data.get("codex_effort", os.getenv("CHANGKE_CODEX_EFFORT", "")))


def _models(raw: bytes) -> list[dict]:
    if len(raw) > 16 * 1024 * 1024:
        raise ValueError
    payload = json.loads(raw)
    rows = payload.get("models") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError
    result = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("visibility") != "list":
            continue
        try:
            model, _ = validate(row.get("slug"), "")
        except ValueError:
            continue
        if not model or model in result:
            continue
        name = row.get("display_name")
        if not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 128:
            name = model
        efforts = []
        levels = row.get("supported_reasoning_levels")
        for level in levels if isinstance(levels, list) else []:
            effort = level.get("effort") if isinstance(level, dict) else level
            effort = "medium" if effort == "mid" else effort
            if isinstance(effort, str) and effort in _EFFORTS and effort not in efforts:
                efforts.append(effort)
        default = row.get("default_reasoning_level")
        default = "medium" if default == "mid" else default
        result[model] = {"id": model, "name": name, "efforts": efforts,
                         "default_effort": default if default in efforts else ""}
    return list(result.values())


def catalog() -> tuple[list[dict], str]:
    """Expose only display metadata. Raw catalogs include private CLI instructions."""
    from homework_codex import _env, _executable, _launcher, _NO_WINDOW

    try:
        exe = _executable()
        with tempfile.TemporaryDirectory(prefix="changke-models-") as cwd:
            for flags in ([], ["--bundled"]):
                try:
                    result = subprocess.run([*_launcher(exe), "debug", "models", *flags], cwd=cwd, env=_env(exe),
                                            creationflags=_NO_WINDOW,
                                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, timeout=8, check=True)
                    choices = _models(result.stdout)
                    if choices:
                        note = "已使用 CLI 内置列表，账号实际可用的模型可能不同。" if flags else ""
                        return choices, note
                except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
                    continue
    except (OSError, RuntimeError):
        pass
    return [], "未能读取 Codex 模型列表，可使用 CLI 默认设置或重新检测。"
