"""Account-local prompt library. Only plain text and enablement settings are persisted."""
from __future__ import annotations

from copy import deepcopy
import json
import re
from uuid import uuid4

import homework_skill as skill
from homework_engines import ENGINES
from homework_jobs import digest, regular
from homework_workspace import _SECRET

_FILE = ".skills.json"
_OPTIONS = {"enabled", "scope", "engines"}
_BODY = {"name", "text"}
_BUILTIN = dict(id=skill.NAME, enabled=True, scope="report", engines=[])


class Stale(ValueError):
    def __init__(self):
        super().__init__("账号或提示词设置已变化，请重新加载。")


def _text(value, limit, *, optional=False, single=False):
    if (not isinstance(value, str) or len(value) > limit or (not optional and not value.strip())
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", value)
            or single and re.search(r"[\r\n\t]", value)):
        raise ValueError(f"请填写有效的纯文本，最多 {limit} 字。")
    if _SECRET.search(value):
        raise ValueError("内容可能含有密钥或登录凭据，请移除后再保存。")
    return value


def _validate(prompt, rows):
    _text(prompt, 8000, optional=True)
    if not isinstance(rows, list) or len(rows) > 20:
        raise ValueError("最多保存 20 条 Skill，请先删除不用的条目。")
    ids, names = set(), set()
    sizes = dict.fromkeys(ENGINES, 0)
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in ids:
            raise ValueError("无效的 Skill。")
        ids.add(row["id"])
        builtin = row["id"] == skill.NAME
        keys = _OPTIONS | {"id"} if builtin else _OPTIONS | _BODY | {"id", "source"}
        if set(row) != keys or not (builtin or re.fullmatch("[0-9a-f]{32}", row["id"])):
            raise ValueError("无效的 Skill 字段。")
        engines = row["engines"]
        if (type(row["enabled"]) is not bool or row["scope"] not in ("report", "all")
                or not isinstance(engines, list) or len(engines) > len(ENGINES)
                or not all(e in ENGINES for e in engines) or len(engines) != len(set(engines))):
            raise ValueError("请选择有效的助手和使用阶段。")
        if builtin:
            name, length = "高分实验报告", len(skill.guidance())
        else:
            name = _text(row["name"], 80, single=True).strip()
            length = len(_text(row["text"], 40000))
            _text(row["source"], 4096, single=True)
        if name.casefold() in names:
            raise ValueError("已有同名 Skill，请换一个名称。")
        names.add(name.casefold())
        if row["enabled"]:
            for engine in engines or ENGINES:
                sizes[engine] += length
    if max(sizes.values()) > 60000:
        raise ValueError("同一助手启用的 Skill 正文合计不能超过 60000 字，请精简或停用部分条目。")


def _display(row):
    if row["id"] == skill.NAME:
        return dict(row, builtin=True, name="高分实验报告", text=skill.guidance(), source="内置 · " + skill.VERSION)
    return dict(row, builtin=False)


def read(root, revision=None):
    path = root / _FILE
    if not root.is_dir() or root.resolve() != root.absolute():
        raise ValueError("请检查账号资料目录。")
    data = {"prompt": "", "skills": [deepcopy(_BUILTIN)]}
    if regular(path):
        try:
            if path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict) or set(data) != {"prompt", "skills"}:
                raise ValueError
            _validate(data["prompt"], data["skills"])
        except (ValueError, TypeError, RecursionError):
            raise ValueError("本机 .skills.json 无法读取，请检查或备份后移走该文件再重试。") from None
    current = digest([str(root), skill.VERSION, data])
    if revision is not None and revision != current:
        raise Stale()
    return dict(success=True, revision=current, prompt=data["prompt"], skills=[_display(r) for r in data["skills"]])


def selection(root, engine):
    """No paths, URLs, disabled items or other providers' instructions reach the model."""
    settings = read(root)
    active = tuple((r["id"], r["name"], r["scope"], r["text"]) for r in settings["skills"]
                   if r["enabled"] and (not r["engines"] or engine in r["engines"]))
    return skill.Selection(settings["prompt"], active)


def change(root, revision, action, payload, *, source="手写"):
    """Caller holds the workflow lock. Store the built-in by reference, never copy it."""
    from homework_workflow import _save

    state = read(root, revision)
    if not isinstance(revision, str) or not isinstance(payload, dict):
        raise ValueError("无效的提示词设置。")
    prompt = state["prompt"]
    rows = []
    for item in state["skills"]:
        row = dict(item)
        if row.pop("builtin"):
            for key in ("name", "text", "source"):
                row.pop(key)
        rows.append(row)
    if action == "prompt" and set(payload) == {"prompt"}:
        prompt = payload["prompt"]
    elif action == "restore" and not payload:
        if any(r["id"] == skill.NAME for r in rows):
            raise ValueError("高分实验报告已经在列表中。")
        rows.insert(0, deepcopy(_BUILTIN))
    elif action == "add" and set(payload) == _OPTIONS | _BODY:
        rows.append(dict(payload, id=uuid4().hex, source=source))
    elif action in ("toggle", "delete", "edit"):
        row = next((r for r in rows if r["id"] == payload.get("id")), None)
        if row is None:
            raise Stale()
        if action == "delete" and set(payload) == {"id"}:
            rows.remove(row)
        elif action == "toggle" and set(payload) == {"id", "enabled"}:
            row["enabled"] = payload["enabled"]
        elif action == "edit" and set(payload) == _OPTIONS | _BODY | {"id"}:
            if row["id"] == skill.NAME:
                display = _display(row)
                if any(payload[k] != display[k] for k in _BODY):
                    raise ValueError("内置原文只读，请另建自定义 Skill。")
                row.update({k: payload[k] for k in _OPTIONS})
            else:
                row.update(payload)
        else:
            raise ValueError("无效的 Skill 修改。")
    else:
        raise ValueError("无效的提示词操作。")
    _validate(prompt, rows)
    _save(root / _FILE, dict(prompt=prompt, skills=rows))
    return read(root)
