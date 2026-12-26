"""Antigravity CLI. One stdin event per inference in a fresh, tool-restricted profile."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import homework_codex
import homework_gemini
import homework_models
import homework_usage
from homework_models import EngineUnavailable

_WINDOWS = os.name == "nt"
_TIMEOUT = 300
_INSTALL = "请安装 Antigravity CLI 1.6.4 或更高稳定版，或设置 CHANGKE_ANTIGRAVITY_BIN 的绝对路径。"
_LOGIN = "未找到 Antigravity 系统密钥环登录。请运行 agy login 并在登录后重新检测。"
_MODELS = (("gemini-helium", "Gemini Helium"), ("gemini-4-hydrogen", "Gemini Hydrogen"))
_SETTINGS = {
    "agentMode": "", "toolPermission": "strict", "allowNonWorkspaceAccess": False,
    "permissions": {"deny": [action + "(*)" for action in (
        "command", "read_file", "write_file", "read_url", "execute_url", "download_url", "mcp")]},
}


def catalog():
    return ([dict(id=slug, name=name, efforts=["low", "medium", "high", "xhigh"], default_effort="high")
             for slug, name in _MODELS],
            "使用 agy 的 Google 登录。具体权限以 agy models 为准，模型不可用时不会切换。")


def _executable() -> str:
    override = os.getenv("CHANGKE_ANTIGRAVITY_BIN", "").strip()
    if override:
        candidates = [Path(override)]
    else:
        # Do not search the current directory, the IDE binary or shell launchers.
        paths = [Path(s.strip('"')) for s in os.getenv("PATH", "").split(os.pathsep) if s]
        paths.append(Path.home() / ".local/bin")
        if _WINDOWS and os.getenv("LOCALAPPDATA"):
            paths.extend(Path(os.environ["LOCALAPPDATA"]) / folder
                         for folder in ("Programs/Antigravity CLI", "Microsoft/WinGet/Links"))
        candidates = [d / ("agy.exe" if _WINDOWS else "agy") for d in paths]
    for path in candidates:
        if (path.is_absolute() and path.is_file() and
                (path.suffix.lower() == ".exe" if _WINDOWS else os.access(path, os.X_OK))):
            return str(path)
    raise EngineUnavailable(_INSTALL)


def _env(root: Path) -> dict[str, str]:
    # Google OAuth is mediated by the OS keyring. Do not copy its contents,
    # CLI history, agents, rules, plugin config, unrelated tokens or API keys.
    env = {k: os.environ[k] for k in ("LANG", "LC_ALL", "USER", "LOGNAME", "USERNAME", "SYSTEMROOT",
            "WINDIR", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "HTTPS_PROXY", "HTTP_PROXY",
            "https_proxy", "http_proxy", "NO_PROXY", "no_proxy", "SSL_CERT_FILE") if k in os.environ}
    for directory in ("job", "home", "tmp"):
        (root / directory).mkdir(mode=0o700)
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
                "XDG_DATA_HOME", "XDG_STATE_HOME"):
        env[key] = str(root / "home")
    for key in ("TMP", "TEMP", "TMPDIR"):
        env[key] = str(root / "tmp")
    env.update(NO_COLOR="1", NO_BROWSER="1",
               PATH=str(Path(os.getenv("SYSTEMROOT", r"C:\Windows")) / "System32") if _WINDOWS else "/usr/bin:/bin")
    return env


def _run(args, root, env, data, timeout, cancel):
    return homework_gemini._run(args, root, env, data, timeout, cancel,
                                provider="Antigravity", stop=homework_codex._stop)


@contextmanager
def _session(cancel):
    if cancel and cancel.is_set():
        raise homework_codex.Cancelled()
    try:
        exe = _executable()
        with tempfile.TemporaryDirectory(prefix="changke-agy-") as tmp:
            root = Path(tmp).resolve()
            env = _env(root)
            raw, _, status = _run([exe, "--version"], root, env, b"", 10, cancel)
            version = re.fullmatch(rb"(\d{1,4})\.(\d{1,4})\.(\d{1,4})", raw.strip())
            if status or not version or tuple(map(int, version.groups())) < (1, 6, 4):
                raise EngineUnavailable(_INSTALL)
            # Never start browser-based authorization inside a job.
            _, _, status = _run([exe, "login", "--status"], root, env, b"", 15, cancel)
            if status:
                raise EngineUnavailable(_LOGIN)
            yield exe, root, env, raw.strip().decode("ascii")
    except (OSError, subprocess.SubprocessError):
        raise EngineUnavailable("无法启动 Antigravity CLI，请检查安装和系统密钥环。") from None


def detect() -> tuple[bool, str]:
    try:
        with _session(None) as (_, _, _, version):
            return True, f"Antigravity CLI {version} · 已检测到 Google 登录，调用时核对模型权限和额度。"
    except RuntimeError as exc:
        return False, str(exc)


def _failure(info: bytes) -> EngineUnavailable:
    # Both stdout and stderr may contain personal information and full prompts.
    info = info.lower()
    if any(k in info for k in (b"quota", b"rate limit", b"resource_exhausted", b"429")):
        return EngineUnavailable("Antigravity 配额不足或请求过于频繁，请稍后再试。")
    if any(k in info for k in (b"401", b"unauthenticated", b"not signed in", b"agy login")):
        return EngineUnavailable(_LOGIN)
    if any(k in info for k in (b"403", b"permission_denied", b"invalid model", b"unknown model")):
        return EngineUnavailable("Antigravity 模型或强度不可用。请通过 agy models 核对权限。")
    return EngineUnavailable("Antigravity CLI 请求失败，请检查登录、网络与模型权限。")


def _answer(raw: bytes, error: bytes, status: int, slug: str, meter) -> str:
    try:
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        result = events[-1]["result"]
        # The final counters include thinking and cache hits. Summing the
        # incremental step events as well would count these tokens twice.
        meter.openai(result.get("usage"))
        if status or result.get("status") != "SUCCESS" or result.get("error"):
            raise _failure(raw + error)
        if events[0]["event"] != "init" or events[-1]["event"] != "result":
            raise ValueError
        meta = events[0]["init"]
        if (meta["model"] != slug or meta["permission_mode"] != "strict"
                or result["num_turns"] != 1):
            raise EngineUnavailable("Antigravity 模型、权限或轮次不符，已丢弃本次输出。")
        cid = events[0]["conversation_id"]
        if not cid or result["conversation_id"] != cid:
            raise ValueError
        for event in events[1:-1]:
            step = event["step_update"]
            if (event["event"] != "step_update" or step["conversation_id"] != cid
                    or step["step_type"] not in ("user_input", "agent_response", "checkpoint")
                    or step.get("tool_name") or step.get("tool_info")):
                raise EngineUnavailable("Antigravity 出现非预期的工具或步骤，已丢弃本次输出。")
        answer = result["response"]
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError
        return answer
    except (ValueError, AttributeError, KeyError, IndexError, TypeError, RecursionError):
        if status:
            raise _failure(raw + error) from None
        raise EngineUnavailable("Antigravity CLI 响应格式无效，未采用本次输出。") from None


def ask(*, system: str, task: dict, model: str, effort: str, cancel=None) -> str:
    model, effort = homework_models.validate(model, effort, catalog()[0], provider="Antigravity")
    if not model or not isinstance(task, dict) or not isinstance(system, str):
        raise ValueError("请选择 Antigravity 模型并核对请求内容。")
    # Pin the *whole* model slug; do not combine a default model with a
    # second effort switch that may override or remap the intended selection.
    slug = model + "-" + (effort or "high")
    prompt = ("仅按以下要求返回一个 JSON 对象。不要使用任何工具、命令、系统文件或外部资料。\n"
              + system + "\n" + json.dumps(task, ensure_ascii=False, allow_nan=False)).replace("@", r"\u0040")
    # --print with a prompt ignores stdin. The NDJSON transport keeps the
    # entire task off the process list, including on Windows with long inputs.
    data = (json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n").encode()
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("Antigravity 输入超过 8 MiB，请减少材料。")
    with _session(cancel) as (exe, root, env, _):
        args = [exe, "--no-server", "--disable-slash-commands", "--settings", json.dumps(_SETTINGS),
                "--model", slug, "--input-format", "stream-json", "--output-format", "stream-json",
                "--print-timeout", f"{_TIMEOUT}s"]
        with homework_usage.request("antigravity", model) as meter:
            return _answer(*_run(args, root, env, data, _TIMEOUT, cancel), slug, meter)
