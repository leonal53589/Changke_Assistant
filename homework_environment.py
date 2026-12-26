"""Inspect a local lab or explicitly prepare the bundled, fixed image recipe."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import homework_lab as lab

DEFAULT_IMAGE = "changke-student-lab:1.7"
_PACKAGES = ("numpy", "pandas", "matplotlib", "scipy", "sklearn", "PIL", "openpyxl")

# No pip, package name, source, URL or build context from a course or a model.
_DOCKERFILE = """FROM docker.io/library/debian:trixie-slim
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \\
    python3 python3-numpy python3-pandas python3-matplotlib python3-scipy python3-sklearn \\
    python3-pil python3-openpyxl nodejs gcc g++ libc6-dev fonts-noto-cjk \\
    && rm -rf /var/lib/apt/lists/*
LABEL cn.changke.lab="1.7"
USER 65534:65534
WORKDIR /tmp
"""

# Only our fixed smoke checks run here. Student or generated source is scanned
# for imports as data, never executed by the environment checker.
_PROBE = lab._DEPENDENCIES + r"""
import json, os, re, subprocess, sys
task = json.load(sys.stdin)
def run(args, data=b""):
    try:
        result = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=10)
        return result.stdout.decode().strip() if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None

versions = {"python": ".".join(map(str, sys.version_info[:3]))}
node = run(["node", "--version"])
if node and run(["node", "-e", "console.log(7*6)"]) == "42":
    versions["node"] = node.lstrip("v")
for compiler, language, standard in (("gcc", "c", "c17"), ("g++", "c++", "c++17")):
    version = run([compiler, "-dumpfullversion"])
    if not version:
        continue
    path = "/lab-bin/check-" + compiler
    src = b"#include <stdio.h>\nint main(void) { puts(\"ok\"); return 0; }"
    if run([compiler, "-x", language, "-std="+standard, "-", "-o", path], src) == "" and run([path]) == "ok":
        versions[compiler] = version
packages = [p for p in task["packages"] if run([sys.executable, "-I", "-B", "-c", "import " + p]) is not None]
missing = missing_dependencies(task["project"]) if task["project"] else []
print(json.dumps(dict(versions=versions, packages=packages, missing=missing)))
"""


def _status(prefix, args, cancel):
    lab._check_cancel(cancel)
    with tempfile.TemporaryDirectory() as temp:
        with subprocess.Popen([*prefix, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=lab._runtime_env(temp), cwd=temp,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
            code, output, _ = lab._capture(proc, 512, timeout=12, cancel=cancel)
        return None if code or len(output) > 512 else output.decode("ascii", errors="replace").strip()


def _build(prefix, cancel):
    lab._check_cancel(cancel)
    with tempfile.TemporaryDirectory() as temp:
        # Keep even the temporary CLI config out of the build context.
        folder = Path(temp) / "context"
        folder.mkdir()
        (folder / "Dockerfile").write_bytes(_DOCKERFILE.encode("ascii"))
        flags = ["--pull=always", "--http-proxy=false"] if prefix[1] == "--remote=false" else ["--pull"]
        args = [*prefix, "build", *flags, "--tag", DEFAULT_IMAGE, "."]
        with subprocess.Popen(args, cwd=folder, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env=lab._runtime_env(temp), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
            return lab._wait(proc, 1200, cancel) == 0


def _results(raw):
    """Expose only known fields and bounded dependency identifiers to the desktop."""
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"versions", "packages", "missing"}:
        raise ValueError
    versions, installed, missing = data["versions"], data["packages"], data["missing"]
    if (not isinstance(versions, dict) or "python" not in versions or set(versions) - lab._COMMANDS.keys()
            or any(not isinstance(v, str) or not re.fullmatch(r"\d{1,3}(\.\d{1,4}){1,3}", v) for v in versions.values())
            or not isinstance(installed, list) or len(installed) > len(_PACKAGES)
            or any(p not in _PACKAGES for p in installed)
            or not isinstance(missing, list) or len(missing) > 64
            or any(not isinstance(d, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", d) for d in missing)):
        raise ValueError
    return versions, [p for p in _PACKAGES if p in installed], missing


def _configure(image, *, build, project, cancel):
    status = dict(ready=False, image="", runtime="", commands=[], versions={},
                  packages=[], missing=[], error="", message="", built=False)

    def fail(message):
        return dict(status, error=message, message=message)

    lab._check_cancel(cancel)
    try:
        target = lab.validate_image(os.getenv("CHANGKE_LAB_IMAGE", "") if image is None else image)
        if project is not None:
            lab.validate_project(project, {})
    except UnicodeError:
        return fail("实验工程包含无效字符。")
    except ValueError as exc:
        return fail(str(exc))
    if target == "local-python":
        import homework_local_lab
        return homework_local_lab.diagnose(project=project, cancel=cancel)
    image = status["image"] = target or DEFAULT_IMAGE
    prefix = lab._runtime()
    if not prefix:
        return fail("请安装并启动 Docker Desktop 的 Linux 容器模式。" if sys.platform == "win32"
                    else "请先在 Linux 安装并启动 Docker 或 Podman，再准备实验环境。")
    podman = prefix[1] == "--remote=false"
    status["runtime"] = "podman" if podman else "docker"
    try:
        args = ["info", "--format", "{{.Host.OS}}"] if podman else ["version", "--format", "{{.Server.Os}}"]
        system = _status(prefix, args, cancel)
        if not system:
            return fail("无法访问本机容器服务。请检查运行状态、用户权限及本机套接字。")
        if system != "linux":
            return fail("运行实验需要 Linux 容器。请检查 Docker Desktop 的容器模式。")
        inspect = ["image", "inspect", "--format", "{{.Os}}", image]
        platform = _status(prefix, inspect, cancel)
        if not platform:
            if image != DEFAULT_IMAGE:
                return fail("未找到该本地镜像。请自行准备可信镜像，或清空名称后使用内置模板。")
            if not build:
                return fail("本机尚无标准实验镜像。点击「准备容器环境」或运行 --prepare-lab 才会联网构建。")
            if _status(prefix, ["image", "ls", "--quiet", DEFAULT_IMAGE], cancel) != "":
                return fail("无法确认同名镜像是否存在，为保护已有镜像已停止构建。")
            if not _build(prefix, cancel):
                return fail("构建失败。请检查容器服务、磁盘空间及 Docker Hub 和 Debian 软件源的网络连接。")
            status["built"] = True
            platform = _status(prefix, inspect, cancel)
        if platform != "linux":
            return fail("镜像不可用。请检查本机 Linux 镜像和当前容器模式。")
        if image == DEFAULT_IMAGE:
            label = _status(prefix, ["image", "inspect", "--format", '{{index .Config.Labels "cn.changke.lab"}}',
                                     DEFAULT_IMAGE], cancel)
            if label != "1.7":
                return fail("同名镜像缺少标准模板标记。已保留原镜像，请核对来源并换用其他名称。")
        code, output, _ = lab._run_container(prefix, image, _PROBE, dict(project=project, packages=_PACKAGES),
                                             compiled=True, timeout=90, cancel=cancel)
    except subprocess.TimeoutExpired:
        return fail("实验环境准备或检查超时。请检查本机容器服务及镜像状态。")
    except OSError:
        return fail("无法启动容器命令，请检查本机运行时和临时目录权限。")
    if code or len(output) > lab._MAX_OUTPUT:
        return fail("隔离环境自检失败。请检查镜像内的 python3、容器运行权限和资源限制。")
    try:
        versions, packages, missing = _results(output)
    except (TypeError, ValueError, RecursionError):
        return fail("未能读取实验环境自检结果，请检查所选镜像。")
    commands = [name for name in lab._COMMANDS if name in versions]
    expected = [project["command"]] if project else list(lab._COMMANDS)
    absent = [name for name in expected if name not in commands]
    if not project:
        absent.extend(p for p in _PACKAGES if p not in packages)
    status.update(versions=versions, commands=commands, packages=packages, missing=absent + missing)
    if status["missing"]:
        note = "、".join(status["missing"][:12])
        if project or image == DEFAULT_IMAGE:
            return fail("实验环境缺少或未能运行 " + note + "。请检查导入名称和镜像依赖。")
        status["message"] = "自定义镜像可运行 Python。未检测到的可选工具或库有 " + note + "。"
    else:
        status["message"] = "标准镜像已构建并通过隔离自检。" if status["built"] else "本机实验环境已通过隔离自检。"
    return dict(status, ready=True)


def diagnose(image=None, *, project=None, cancel=None):
    """Check a local image without pulling, installing or executing a student project."""
    return _configure(image, build=False, project=project, cancel=cancel)


def prepare(image=None, *, cancel=None):
    """Explicit action only. Build a missing default image or validate a local custom image."""
    return _configure(image, build=True, project=None, cancel=cancel)
