"""Opt-in offline Python runner on Linux. No unisolated or network fallback."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

import homework_lab as lab

_IMAGE = "local-python"
_TOOLS = ("/usr/bin/bwrap", "/usr/bin/systemd-run", "/usr/bin/systemctl", "/usr/bin/python3")


def capabilities():
    available = (sys.platform == "linux" and os.geteuid() != 0
                 and all(os.access(p, os.X_OK) for p in _TOOLS)
                 and Path("/sys/fs/cgroup/cgroup.controllers").is_file())
    return dict(enabled=True, ready=available, image=_IMAGE, commands=["python"] if available else [],
                error="" if available else "本机隔离 Python 需要 Linux 普通用户、Bubblewrap、systemd 用户服务和 cgroup v2。")


def _command(unit, code):
    # Bind only the system interpreter, its standard library and shared libraries.
    # No project, home, /etc, /sys, host /proc, bus sockets or local Python site.
    version = Path("/usr/bin/python3").resolve().name
    if not version.startswith("python3.") or not version[8:].isdigit():
        raise ValueError("无法识别系统 Python 的标准库。")
    args = ["/usr/bin/systemd-run", "--user", "--pipe", "--wait", "--quiet", "--collect",
            "--unit=" + unit]
    for prop in ("MemoryMax=512M", "MemorySwapMax=0", "TasksMax=32", "CPUQuota=100%",
                 "RuntimeMaxSec=30", "TimeoutStopSec=2", "NoNewPrivileges=yes",
                 "LimitCORE=0", "LimitFSIZE=67108864", "LimitNOFILE=128", "KillMode=control-group"):
        args.extend(["-p", prop])
    args.extend(["/usr/bin/bwrap", "--new-session", "--die-with-parent", "--unshare-all",
                 "--unshare-user", "--unshare-net", "--cap-drop", "ALL", "--clearenv",
                 "--setenv", "LANG", "C.UTF-8", "--setenv", "HOME", "/tmp",
                 "--setenv", "PATH", "/usr/bin", "--dev", "/dev", "--tmpfs", "/tmp",
                 "--ro-bind", "/usr/bin/python3", "/usr/bin/python3",
                 "--ro-bind", "/usr/lib/" + version, "/usr/lib/" + version])
    for name in ("x86_64-linux-gnu", "aarch64-linux-gnu"):
        directory = "/usr/lib/" + name
        if Path(directory).is_dir():
            args.extend(["--ro-bind", directory, directory])
    if Path("/usr/lib64").is_dir():
        args.extend(["--ro-bind", "/usr/lib64", "/usr/lib64", "--symlink", "usr/lib64", "/lib64"])
    args.extend(["--symlink", "usr/lib", "/lib", "--chdir", "/tmp",
                 "/usr/bin/python3", "-I", "-B", "-u", "-S", "-c", code])
    return args


def _isolated(program, body, cancel):
    # Pass only a bounded pipe to the transient service, never a host working directory.
    unit = "changke-lab-" + uuid4().hex + ".service"
    env = {k: os.environ[k] for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "HOME") if k in os.environ}
    env.update(PATH="/usr/bin:/bin", LANG="C.UTF-8")
    if cancel and cancel.is_set():
        from homework_codex import Cancelled
        raise Cancelled()
    with subprocess.Popen(_command(unit, program), cwd="/", env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        with ThreadPoolExecutor(max_workers=3) as pool:
            def write():
                with proc.stdin:
                    proc.stdin.write(body)
            pool.submit(write)
            stdout = pool.submit(proc.stdout.read, lab._PROJECT_REPLY_LIMIT + 1)
            stderr = pool.submit(proc.stderr.read, lab._MAX_OUTPUT + 1)
            deadline = time.monotonic() + 37
            try:
                while proc.poll() is None:
                    if cancel and cancel.is_set():
                        from homework_codex import Cancelled
                        raise Cancelled()
                    if time.monotonic() > deadline:
                        raise TimeoutError
                    if ((stdout.done() and len(stdout.result()) > lab._PROJECT_REPLY_LIMIT)
                            or (stderr.done() and len(stderr.result()) > lab._MAX_OUTPUT)):
                        raise ValueError("实验输出超限。")
                    time.sleep(.05)
                return proc.returncode, stdout.result(), stderr.result()
            finally:
                if proc.poll() is None:
                    try:
                        subprocess.run(["/usr/bin/systemctl", "--user", "stop", unit], cwd="/", env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       timeout=4)
                    except (OSError, subprocess.SubprocessError):
                        # Preserve the original cancellation or timeout, even if the
                        # service manager disappears during cleanup.
                        pass
                    finally:
                        proc.kill()


def execute(task, files, cancel=None):
    def fail(reason, attempted=False, code=None):
        return dict(ok=False, attempted=attempted, exit_code=code, error=reason, stdout="", artifacts={})

    info = capabilities()
    if not info["ready"]:
        return fail(info["error"])
    project = task.get("project")
    if not project:
        project = dict(command="python", entry="main.py", files={"main.py": task["source"]})
    lab.validate_project(project, files)
    if project["command"] != "python":
        return fail("本机隔离 Python 仅支持标准库，请切换至已配置工具链的容器。")
    hashes = {k: sha256(v).hexdigest() for k, v in files.items()}
    body = json.dumps(dict(project=project, files={k: base64.b64encode(v).decode() for k, v in files.items()},
                           hashes=hashes)).encode()
    # A marker separates sandbox startup errors from actual experiment failures.
    program = "import sys; print('CK_LAB_READY', file=sys.stderr, flush=True)\n" + lab._PROJECT
    try:
        code, out, err = _isolated(program, body, cancel)
    except (OSError, subprocess.SubprocessError, ValueError):
        return fail("隔离环境启动失败、超时或输出超限，请检查 Bubblewrap 和 systemd 用户服务。")
    truncated = len(err) > lab._MAX_OUTPUT or len(out) > lab._PROJECT_REPLY_LIMIT
    _, marker, err = err.partition(b"CK_LAB_READY\n")
    if not marker:
        return fail("未能启动隔离 Python，请检查用户命名空间、Bubblewrap 和 systemd 用户服务。")
    if truncated:
        return fail("实验输出过长，请精简后重试。", True, code)
    if code == 127 and b"CHANGKE_MISSING:" in err:
        return fail(lab._missing_error(err))
    if code:
        return fail(f"实验退出码 {code}。" + err.decode(errors="replace").strip(), True, code)
    try:
        text, artifacts = lab._result(out, project, hashes)
    except Exception:
        return fail("隔离实验输出或输入校验不匹配。", True, code)
    if not (text or artifacts):
        return fail("隔离实验没有产生可核对的结果。", True, code)
    return dict(ok=True, attempted=True, exit_code=0, stdout=text, error="", artifacts=artifacts)


def diagnose(project=None, cancel=None):
    sample = ("import sys, os, socket\n"
              "assert not any(os.path.exists(p) for p in ('/home', '/etc', '/run', '/proc', '/sys'))\n"
              "assert os.getcwd() == '/tmp/experiment' and os.environ.get('HOME') == '/tmp'\n"
              "assert not any(n != 'lo' for i,n in socket.if_nameindex())\n"
              "print(sys.version.split()[0])")
    # Never execute a submitted project as part of detection.
    result = execute({"source": sample}, {}, cancel)
    missing = []
    if project and result["ok"]:
        lab.validate_project(project, {})
        if project["command"] != "python":
            missing = [project["command"]]
        else:
            code = lab._DEPENDENCIES + "\nimport sys,json; print(json.dumps(missing_dependencies(json.load(sys.stdin))))"
            try:
                status, data, _ = _isolated(code, json.dumps(project).encode(), cancel)
                if status or len(data) > lab._MAX_OUTPUT:
                    raise ValueError
                missing = json.loads(data)
                if (not isinstance(missing, list) or len(missing) > 64
                        or any(not isinstance(dep, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", dep)
                               for dep in missing)):
                    raise ValueError
            except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
                missing = []
                result.update(ok=False, error="依赖检查未完成，请检查隔离 Python 的运行状态。")
        if missing:
            error = "本机隔离 Python 不包含 " + "、".join(missing[:8]) + "。请切换到已准备的容器环境。"
            result.update(ok=False, error=error)
    ok = result["ok"]
    return dict(ready=ok, image=_IMAGE, runtime="bubblewrap", commands=["python"] if ok else [],
                versions={"python": result["stdout"]} if ok else {}, packages=[], missing=missing, built=False,
                error=result["error"], message="隔离 Python 可用，仅支持标准库，无网络。" if ok else result["error"])
