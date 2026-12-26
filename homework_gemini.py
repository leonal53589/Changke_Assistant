"""Gemini CLI 0.64: single-turn, tool-free requests in a disposable profile."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import homework_usage
from homework_codex import Cancelled
from homework_models import EngineUnavailable

_WINDOWS = os.name == "nt"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MIB = 1024 * 1024
_TIMEOUT = 300
_LOGIN = "请填写 Gemini API Key，或在终端运行 gemini 并使用有权限的 Google 账号登录后重新检测。"
_INSTALL = "未找到 Gemini CLI，请安装后重新检测，或设置 CHANGKE_GEMINI_BIN 绝对路径。"
_LEVELS = ("low", "medium", "high")
# CLI 0.64 promotes 3.5 Flash and 3.1 Flash Lite for API-key accounts, which
# also bypasses overrides matched against the original model ID. Omit those IDs.
_MODELS = (
    ("gemini-3.8-flash", "Gemini 3.8 Flash", _LEVELS),
    ("gemini-3.1-pro-preview", "Gemini 3.1 Pro Preview", _LEVELS),
    ("gemini-3.5-flash-lite", "Gemini 3.5 Flash Lite", ("minimal", *_LEVELS)),
    ("gemini-3-flash-preview", "Gemini 3 Flash Preview", ("minimal", *_LEVELS)),
)


def catalog() -> tuple[list[dict], str]:
    # CLI 0.64's chat-base-3 sets HIGH, regardless of the underlying API default.
    return ([dict(id=mid, name=name, efforts=list(levels), default_effort="high")
             for mid, name, levels in _MODELS],
            "按 Gemini CLI 0.64 内置模型列出，实际可用性取决于 Google 账号权限和配额。")


def key(value: str | None = None) -> str:
    if value is None:
        value = os.getenv("GEMINI_API_KEY", "")
    if not isinstance(value, str) or (value.strip() and not re.fullmatch(r"[!-~]{8,512}", value.strip())):
        raise ValueError("请检查 Gemini API Key 格式。")
    return value.strip()


def _find(*names: str) -> Path | None:
    # Never let Windows search the current working directory for an executable.
    folders = [Path(p.strip('"')) for p in os.getenv("PATH", "").split(os.pathsep) if p]
    if _WINDOWS:
        for key, subdir in (("APPDATA", "npm"), ("PROGRAMFILES", "nodejs"), ("LOCALAPPDATA", "Programs/nodejs")):
            if os.getenv(key):
                folders.append(Path(os.environ[key]) / subdir)
    else:
        folders.extend([Path.home() / ".local/bin", Path.home() / ".npm-global/bin",
                        *sorted((Path.home() / ".nvm/versions/node").glob("v*/bin"), reverse=True),
                        *sorted(Path("/usr/local/lib/nodejs").glob("node-*/bin"), reverse=True)])
    return next((p / name for p in folders if p.is_absolute() for name in names
                 if (p / name).is_file() and (_WINDOWS or os.access(p / name, os.X_OK))), None)


def _launcher() -> list[str]:
    override = os.getenv("CHANGKE_GEMINI_BIN", "").strip()
    path = Path(override) if override else (_find("gemini.exe", "gemini.cmd") if _WINDOWS else _find("gemini"))
    if not path or not path.is_absolute() or not path.is_file():
        raise EngineUnavailable(_INSTALL)
    if not _WINDOWS or path.suffix.lower() == ".exe":
        return [str(path)]
    if path.suffix.lower() != ".cmd":
        raise EngineUnavailable(_INSTALL)
    # npm shims invoke cmd.exe, which expands shell metacharacters in paths.
    folder = path.parent
    modules = folder.parent if folder.name == ".bin" else folder / "node_modules"
    entry = modules / "@google/gemini-cli/bundle/gemini.js"
    node = folder / "node.exe"
    if not node.is_file():
        node = _find("node.exe")
    if not node or not entry.is_file():
        raise EngineUnavailable("找不到 npm 的 Gemini 入口或 node.exe，请检查 Node.js 和 Gemini CLI 安装。")
    return [str(node), str(entry)]


def _oauth() -> Path:
    home = Path(os.environ.get("GEMINI_CLI_HOME") or Path.home())
    cache = home / ".gemini/oauth_creds.json"
    if not cache.is_absolute() or cache.is_symlink() or not cache.is_file() or not cache.stat().st_size:
        raise EngineUnavailable(_LOGIN)
    return cache


def _profile(root: Path, exe: str, system: str, model: str, effort: str, use_key: bool) -> dict[str, str]:
    # System settings have higher precedence. Never bypass managed policies or
    # permit local commands from an unexamined system configuration.
    system_dir = Path(r"C:\ProgramData\gemini-cli" if _WINDOWS else
                      "/Library/Application Support/GeminiCli" if sys.platform == "darwin" else "/etc/gemini-cli")
    if (os.getenv("GEMINI_CLI_SYSTEM_SETTINGS_PATH") or os.getenv("GEMINI_CLI_SYSTEM_DEFAULTS_PATH")
            or any((system_dir / name).exists() for name in ("settings.json", "system-defaults.json", "policies"))):
        raise EngineUnavailable("检测到系统级 Gemini 配置，无法确认工具已隔离，已暂停调用。")
    home = root / "home"
    profile = home / ".gemini"
    profile.mkdir(parents=True, mode=0o700)
    for name in ("job", "tmp"):
        (root / name).mkdir(mode=0o700)
    generation = {"responseMimeType": "application/json",
                  "thinkingConfig": {"thinkingLevel": (effort or "high").upper()}}
    settings = {
        "security": {"auth": {"selectedType": "gemini-api-key" if use_key else "oauth-personal"},
                     "disableYoloMode": True},
        "general": {"maxAttempts": 1, "retryFetchErrors": False, "enableAutoUpdate": False,
                    "enableAutoUpdateNotification": False, "plan": {"enabled": False}},
        "model": {"maxSessionTurns": 1, "skipNextSpeakerCheck": True},
        "modelConfigs": {"customOverrides": [{"match": {"model": model},
                          "modelConfig": {"generateContentConfig": generation}}]},
        "tools": {"core": [], "useRipgrep": False},
        "admin": {k: {"enabled": False} for k in ("mcp", "skills", "extensions")},
        "mcpServers": {}, "hooksConfig": {"enabled": False}, "skills": {"enabled": False},
        "experimental": {"enableAgents": False, "autoMemory": False},
        "context": {"fileName": f"disabled-{root.name}.md"},
        "advanced": {"ignoreLocalEnv": True}, "telemetry": {"enabled": False},
        "privacy": {"usageStatisticsEnabled": False},
    }
    (profile / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    # Headless mode requires a trusted cwd. Trust only this newly created empty
    # directory, never the source project, material folders or user's profile.
    (profile / "trustedFolders.json").write_text(json.dumps({str(root / "job"): "TRUST_FOLDER"}), encoding="utf-8")
    (root / "deny.toml").write_text('[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 999\n', encoding="utf-8")
    (root / "system.md").write_text(
        "仅对输入的 JSON 数据进行推理，不能使用工具、命令或外部资料。只输出一个 JSON 对象。\n" + system,
        encoding="utf-8")
    # The OAuth loader reads this path directly. All token refresh writes, CLI
    # history, logs and configuration changes stay in the disposable home.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "HTTPS_PROXY", "HTTP_PROXY",
                                     "https_proxy", "http_proxy", "NO_PROXY", "no_proxy", "SSL_CERT_FILE")
           if k in os.environ}
    env.update({k: str(home) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "GEMINI_CLI_HOME")})
    env.update({k: str(root / "tmp") for k in ("TMP", "TEMP", "TMPDIR")})
    env.update(PATH=os.pathsep.join([str(Path(exe).parent), os.defpath]),
               GEMINI_SYSTEM_MD=str(root / "system.md"), GEMINI_CLI_NO_RELAUNCH="true",
               NO_BROWSER="true", NO_COLOR="1",
               NODE_OPTIONS="--dns-result-order=ipv4first")
    if not use_key:
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(_oauth())
    return env


def _failure(text: bytes, status=0, use_key=False) -> RuntimeError:
    # CLI diagnostics can contain complete prompts, local paths or OAuth details.
    text = text.lower()
    if not use_key and b"ineligibletier" in text:
        if b"individual" in text and b"no longer supported" in text:
            return EngineUnavailable("Google 已停止为当前个人账号提供 Gemini CLI 登录额度。请填写 Gemini API Key，或使用有权限的账号。")
        return EngineUnavailable("当前 Google 账号无 Gemini CLI 使用权限，请检查账号资格或填写 Gemini API Key。")
    if (status == 41 or re.search(rb"\b401\b", text) or any(word in text for word in (
            b"authentication", b"invalid_grant", b"manual authorization", b"log in", b"api_key_invalid"))):
        if use_key:
            return EngineUnavailable("Gemini API Key 验证失败，请检查密钥和网络。")
        return EngineUnavailable("Gemini 登录验证失败，请检查网络。" + _LOGIN)
    if re.search(rb"\b429\b", text) or any(word in text for word in (b"quota", b"resource_exhausted", b"rate limit")):
        return EngineUnavailable("Gemini 配额不足或请求过于频繁，请稍后重试或切换模型。")
    if re.search(rb"\b40[34]\b", text) or any(word in text for word in (b"not found", b"permission_denied", b"invalid_argument")):
        return EngineUnavailable("Gemini 账号权限不足或模型参数不可用，请重新选择模型。")
    return EngineUnavailable("Gemini CLI 调用失败，请检查登录、网络、配额和模型权限。")


def _answer(raw: bytes, error: bytes, status: int, model: str, secret="", meter=None) -> str:
    try:
        result = json.loads(raw)
        if meter is not None:
            meter.gemini(result, model)
        if status:
            raise _failure(raw + error, status, bool(secret))
        if result.get("error"):
            raise _failure(raw, use_key=bool(secret))
        stats = result["stats"]
        if stats["tools"]["totalCalls"] != 0:
            raise EngineUnavailable("Gemini 尝试调用工具，已丢弃结果。")
        used = stats["models"]
        if set(used) != {model} or used[model]["api"]["totalRequests"] != 1:
            raise EngineUnavailable("Gemini 实际使用的模型或请求次数不符，请选择其他可用模型。")
        answer = result["response"]
        if not isinstance(answer, str) or not answer.strip() or (secret and secret in answer):
            raise ValueError
        return answer
    except (KeyError, AttributeError, TypeError, ValueError, RecursionError):
        if status:
            raise _failure(raw + error, status, bool(secret)) from None
        raise RuntimeError("Gemini CLI 未返回完整的 JSON 响应，请检查 CLI 版本。") from None


def _stop(process):
    try:
        if _WINDOWS:
            process.kill()  # direct node.exe, relaunch disabled
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=5)


def _run(args, root, env, payload, timeout, cancel, *, provider="Gemini", stop=_stop):
    # Seekable handles avoid blocking on a full pipe during OAuth checks/cancellation on Windows.
    with (tempfile.TemporaryFile(dir=root) as inp, tempfile.TemporaryFile(dir=root) as out,
          tempfile.TemporaryFile(dir=root) as err):
        inp.write(payload)
        inp.seek(0)
        if cancel and cancel.is_set():
            raise Cancelled()
        process = subprocess.Popen(args, cwd=root / "job", env=env, stdin=inp, stdout=out, stderr=err,
                                   creationflags=_NO_WINDOW, start_new_session=not _WINDOWS)
        try:
            deadline = time.monotonic() + timeout
            while True:
                if cancel and cancel.is_set():
                    raise Cancelled()
                if time.monotonic() >= deadline:
                    raise EngineUnavailable(f"{provider} CLI 调用超时，已停止本次请求。")
                if os.fstat(out.fileno()).st_size > 8 * _MIB or os.fstat(err.fileno()).st_size > _MIB:
                    raise RuntimeError(f"{provider} CLI 输出超过限制，已停止本次请求。")
                if process.poll() is not None:
                    out.seek(0)
                    err.seek(0)
                    return out.read(8 * _MIB), err.read(_MIB), process.returncode
                time.sleep(0.15)
        finally:
            if process.poll() is None:
                stop(process)


def _version(cmd, root, env, cancel):
    raw, _, status = _run([*cmd, "--version"], root, env, b"", 10, cancel)
    match = re.fullmatch(rb"([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})", raw.strip())
    if status or not match or tuple(map(int, match.groups())) < (0, 64, 0):
        raise EngineUnavailable("请安装 Gemini CLI 0.64.0 或更高稳定版本与配套 Node.js。")
    return raw.strip().decode("ascii")


def detect(api_key=None) -> tuple[bool, str]:
    try:
        use_key = bool(key(api_key))
        cmd = _launcher()
        with tempfile.TemporaryDirectory(prefix="changke-gemini-") as tmp:
            root = Path(tmp).resolve()
            env = _profile(root, cmd[0], "", _MODELS[0][0], "", use_key)
            version = _version(cmd, root, env, None)
        if use_key:
            return True, f"Gemini CLI {version} · 已检测到 API Key，调用时验证有效性。"
        return True, f"Gemini CLI {version} · 已检测到 Google 登录缓存，个人账号需填写 Gemini API Key。"
    except (ValueError, RuntimeError) as exc:
        return False, str(exc)
    except (OSError, subprocess.SubprocessError):
        return False, "无法启动 Gemini CLI，请检查安装与 Node.js。"


def ask(*, system: str, task: dict, model: str, effort: str, cancel=None, api_key=None, images=()) -> str:
    from homework_vision import checked_images
    if cancel and cancel.is_set():
        raise Cancelled()
    if not isinstance(model, str) or not isinstance(effort, str):
        raise ValueError("请选择 Gemini 模型和推理强度。")
    model = model or _MODELS[0][0]  # An explicit model avoids the auto-router's separate prompt.
    choice = next((row for row in _MODELS if row[0] == model), None)
    if not choice or (effort and effort not in choice[2]):
        raise ValueError("Gemini 模型或推理强度无效，请重新选择。")
    if not isinstance(task, dict) or not isinstance(system, str):
        raise ValueError("Gemini 输入格式无效。")
    # The CLI parses slash commands and expands @file references *before* tool policies.
    # A JSON object cannot start with slash, and \u0040 preserves the original value.
    payload = json.dumps(task, ensure_ascii=False, allow_nan=False).replace("@", r"\u0040").encode()
    # Only our generated basenames can trigger CLI preloading. Never pass a
    # user-controlled path, prompt or @ reference on the command line.
    files = {f"image-{i:02}.png": data for i, data in enumerate(checked_images(images), 1)}
    payload += b"".join(f"\n@{name}\n".encode("ascii") for name in files)
    if len(payload) > 8 * _MIB:
        raise ValueError("Gemini 的文本输入超过 8 MiB，请减少材料。")
    secret = key(api_key)
    try:
        cmd = _launcher()
        with tempfile.TemporaryDirectory(prefix="changke-gemini-") as tmp:
            root = Path(tmp).resolve()
            env = _profile(root, cmd[0], system, model, effort, bool(secret))
            _version(cmd, root, env, cancel)
            for name, data in files.items():
                with (root / "job" / name).open("xb") as stream:
                    stream.write(data)
            if secret:
                env["GEMINI_API_KEY"] = secret
            args = [*cmd, "--prompt", "请只返回 JSON 对象。", "--output-format", "json",
                    "--model", model, "--approval-mode", "default", "--extensions", "none",
                    "--admin-policy", str(root / "deny.toml")]
            with homework_usage.request("gemini", model) as meter:
                return _answer(*_run(args, root, env, payload, _TIMEOUT, cancel), model, secret, meter)
    except (OSError, subprocess.SubprocessError):
        raise EngineUnavailable("无法运行 Gemini CLI，请检查安装与 Node.js。") from None
