"""Optional, offline project runner. Never run generated code on the host."""
from __future__ import annotations

import base64
from hashlib import sha256
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from homework_materials import archive_data
from homework_inputs import DATA, MAX_DATA, MAX_FILES, clean_image, input_origin, prepare_inputs, safe_part


_MAX_OUTPUT = 16 * 1024
_MAX_DATA = MAX_DATA
_DATA = {".csv", ".tsv", ".json", ".txt", ".npy", ".npz", ".xlsx", ".png", ".jpg", ".jpeg"}


def lab_inputs(materials: list[Path], *, sources=None) -> dict[str, bytes]:
    """Only bounded data copies. Avoid confusing a same-name example with observations."""
    def allowed(path):
        # Personal spreadsheets contribute visible text only. Never give an experiment
        # the raw workbook, including hidden sheets, comments or document metadata.
        return _DATA if input_origin(path)[0] == "作业附件" else _DATA - {".xlsx"}

    entries = []
    remaining = _MAX_DATA
    direct = [path for path in materials if path.suffix.lower() in allowed(path) and not path.name.startswith(".")
              and path.name.isprintable() and "\\" not in path.name and not path.is_symlink() and path.is_file()]
    for path in direct:
        if not remaining or len(entries) >= 16:
            break
        if path.stat().st_size > remaining:
            continue
        with path.open("rb") as fp:
            data = fp.read(remaining + 1)
        if len(data) <= remaining:
            entries.append((path.name, data, path))
            remaining -= len(data)
    selected = Counter(path.name.casefold() for path in direct)
    loaded = Counter(name.casefold() for name, _, _ in entries)
    if any(count > 1 and loaded[name] != count for name, count in selected.items()):
        raise ValueError("同名数据无法全部加入隔离实验，尚未调用模型。请减少输入，最多 16 份、合计 8 MiB。")
    for path in materials:
        if not remaining or len(entries) >= 16:
            break
        if path.suffix.lower() != ".zip":
            continue
        for name, data in archive_data(path, allowed(path), remaining).items():
            if name.startswith("."):
                continue
            entries.append((name, data, path))
            remaining -= len(data)
            if not remaining or len(entries) >= 16:
                break

    counts = Counter(name.casefold() for name, _, _ in entries)
    reserved = set(counts)
    files = {}
    serial = 0
    for name, data, path in entries:
        alias = name
        if counts[name.casefold()] > 1:
            # Rename every ambiguous entry, including the first one, so the
            # original name cannot accidentally resolve to an instructor sample.
            while alias.casefold() in reserved:
                serial += 1
                alias = f"input-{serial:02}{Path(name).suffix}"
            reserved.add(alias.casefold())
        files[alias] = data
        if sources is not None:
            origin, relative = input_origin(path)
            if path.suffix.lower() == ".zip":
                relative += "/" + name
            sources[alias] = f"{origin} · {relative}"
    return files


_COMMANDS = {"python": {".py"}, "node": {".js", ".mjs", ".cjs"},
             "gcc": {".c"}, "g++": {".cpp", ".cc", ".cxx"}}
_SOURCE_EXT = set.union(*_COMMANDS.values()) | {".h", ".hpp", ".hh", ".json"}
_IMAGES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}
_OUTPUTS = set(_IMAGES) | {".csv", ".tsv", ".json", ".txt"}
_MAX_ARTIFACTS = 4 * 1024 * 1024
_PROJECT_REPLY_LIMIT = 6 * 1024 * 1024


def validate_image(image: str) -> str:
    if not isinstance(image, str):
        raise ValueError("请填写有效的本地容器镜像名称。")
    image = image.strip()
    if image and (len(image) > 255 or not re.fullmatch(
            r"(?:[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?/)?(?:[a-z0-9][a-z0-9._-]*/)*"
            r"[a-z0-9][a-z0-9._-]*(?::[a-zA-Z0-9_][a-zA-Z0-9._-]{0,127})?(?:@sha256:[0-9a-f]{64})?", image)):
        raise ValueError("请填写有效的本地容器镜像名称。")
    return image


def _runtime():
    if sys.platform == "win32":
        # Some Windows versions search the current directory before PATH.
        # A downloaded lookalike or a .cmd wrapper must never be launched.
        binary = shutil.which("docker.exe")
        if (binary and Path(binary).is_absolute() and Path(binary).name.lower() == "docker.exe"
                and Path(binary).parent not in (Path("."), Path.cwd())):
            return [binary, "--host=npipe:////./pipe/docker_engine"]
    elif sys.platform == "linux":
        docker = shutil.which("docker")
        if docker and Path(docker).is_absolute() and Path(docker).parent != Path.cwd():
            return [docker, "--host=unix:///var/run/docker.sock"]
        podman = shutil.which("podman")
        if podman and Path(podman).is_absolute() and Path(podman).parent != Path.cwd():
            return [podman, "--remote=false"]
    return []


def lab_capabilities(*, image=None):
    """Local preflight only. An installed daemon or compiler may still be offline."""
    try:
        image = validate_image(os.getenv("CHANGKE_LAB_IMAGE", "") if image is None else image)
    except ValueError as exc:
        return dict(enabled=False, ready=False, image="", commands=[], error=str(exc))
    if image == "local-python":
        import homework_local_lab
        return homework_local_lab.capabilities()
    reason = ""
    if not image:
        reason = "未配置本地实验镜像。"
    elif not _runtime():
        reason = ("请安装并启动 Docker Desktop 的 Linux 容器模式。" if sys.platform == "win32"
                  else "隔离实验需要 Linux 上的 Docker 或 Podman，或 Windows 上的 Docker Desktop。")
    return dict(enabled=bool(image), ready=not reason, image=image, commands=list(_COMMANDS) if not reason else [],
                error=reason)


def validate_project(project, files):
    """Allow structured requests only. Never forward arbitrary command-line arguments."""
    if (not isinstance(project, dict) or set(project) - {"command", "entry", "files", "outputs"}
            or not isinstance(project.get("command"), str) or project["command"] not in _COMMANDS):
        raise ValueError("仅支持 python、node、gcc、g++ 实验。")
    sources = project.get("files")
    entry = project.get("entry")
    if not isinstance(sources, dict) or not 1 <= len(sources) <= 32:
        raise ValueError("实验工程需要 1 到 32 个源码文件。")
    if (not isinstance(entry, str) or entry not in sources
            or Path(entry).suffix.lower() not in _COMMANDS[project["command"]]):
        raise ValueError("实验入口与指定命令不匹配。")
    outputs = project.get("outputs", [])
    if not isinstance(outputs, list) or len(outputs) > 8:
        raise ValueError("请声明至多 8 个实验输出文件。")
    used = {name.casefold() for name in files}
    normalized = []
    for name in outputs:
        if isinstance(name, str):
            name = name.removeprefix("./")
        if (not safe_part(name) or name.casefold() in used or Path(name).suffix.lower() not in _OUTPUTS):
            raise ValueError("实验输出需为独立的图片、CSV、TSV、JSON 或 TXT 文件。")
        used.add(name.casefold())
        normalized.append(name)
    remaining = 256 * 1024
    for name, content in sources.items():
        parts = name.split("/") if isinstance(name, str) else []
        if (not 1 <= len(parts) <= 8 or not all(safe_part(part) for part in parts)
                or any("/".join(parts[:i]).casefold() in used for i in range(1, len(parts)+1))
                or any(old.startswith(name.casefold() + "/") for old in used)
                or Path(name).suffix.lower() not in _SOURCE_EXT
                or not isinstance(content, str) or "\x00" in content or (name == entry and not content.strip())):
            raise ValueError("实验源码路径或内容无效，请检查重名、文件类型与入口。")
        remaining -= len(content.encode("utf-8"))
        if remaining < 0:
            raise ValueError("实验源码总大小不能超过 256 KiB。")
        used.add(name.casefold())
    if normalized != outputs:
        project["outputs"] = normalized


# Run the scanner inside the same isolated interpreter as the experiment.
# Only check unconditional imports. A failed parse must reach the real
# interpreter to produce useful syntax errors for the repair turn.
_DEPENDENCIES = r"""
def missing_dependencies(project):
    import ast, importlib.util, posixpath, re
    cmd = project["command"]
    sources = project["files"]
    entry = project["entry"]
    if cmd == "node":
        import subprocess
        pattern = (r"(?m)^[ \t]*(?:import[ \t]+(?:[^\n;]*?[ \t]+from[ \t]+)?|"
                   r"(?:(?:const|let|var)[ \t]+[^=\n]+=[ \t]*)?require[ \t]*\([ \t]*)"
                   r"['\"]([a-zA-Z][a-zA-Z0-9_-]{0,63})['\"]")
        modules = sorted(set(re.findall(pattern, sources[entry])))[:64]
        if not modules:
            return []
        script = ("const s=JSON.parse(require('fs').readFileSync(0,'utf8'));"
                  "console.log(JSON.stringify(s.filter(n=>{try{require.resolve(n);return false}"
                  "catch(e){return e.code==='MODULE_NOT_FOUND'}})))")
        try:
            proc = subprocess.run(["node", "-e", script], input=json.dumps(modules).encode(),
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
            return json.loads(proc.stdout) if proc.returncode == 0 else []
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return []
    if cmd != "python":
        return []
    todo = [entry]
    visited, external = set(), set()
    while todo:
        filename = todo.pop()
        if filename in visited:
            continue
        visited.add(filename)
        try:
            tree = ast.parse(sources[filename])
        except (SyntaxError, ValueError, RecursionError):
            continue
        for node in tree.body:
            if isinstance(node, ast.Import):
                names = (alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                names = (node.module,)
            else:
                continue
            for name in names:
                module = name.split(".")[0]
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", module):
                    continue
                # Project keys always use '/', including in a native Windows probe.
                paths = (posixpath.join(posixpath.dirname(entry), module), module)
                local = False
                for part in paths:
                    if part + ".py" in sources:
                        todo.append(part + ".py")
                        local = True
                    if any(s.startswith(part + "/") for s in sources):
                        local = True
                if not local and len(external) < 64:
                    external.add(module)
    return sorted(m for m in external if importlib.util.find_spec(m) is None)
"""


def _missing_error(stderr: bytes) -> str:
    prefix = b"CHANGKE_MISSING:"
    if stderr.startswith(prefix) and len(stderr) <= _MAX_OUTPUT:
        try:
            deps = json.loads(stderr[len(prefix):])
            if (isinstance(deps, list) and 1 <= len(deps) <= 64
                    and all(isinstance(i, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", i) for i in deps)):
                return "实验环境缺少模块 " + "、".join(deps[:8]) + "。请检查导入名或选择包含所需依赖的实验环境。"
        except (ValueError, RecursionError):
            pass
    return "请检查本地容器、镜像、python3 和所需编译器的可用性。"


# This code is only a -c argument of the interpreter INSIDE a disposable Linux
# container. All source/data enter via stdin. No workspace directory is mounted.
_STAGE = _DEPENDENCIES + """
import base64, hashlib, json, os, sys
task = json.load(sys.stdin)
project = task.get("project") or dict(command="python", entry="lab.py", files={"lab.py": task["source"]})
missing = missing_dependencies(project)
if missing:
    print("CHANGKE_MISSING:" + json.dumps(missing), file=sys.stderr)
    sys.exit(127)
os.mkdir("experiment")
os.chdir("experiment")
for name, data in task["files"].items():
    with open(name, "xb") as f:
        f.write(base64.b64decode(data, validate=True))
    with open(name, "rb") as f:
        if hashlib.sha256(f.read()).hexdigest() != task["hashes"][name]:
            sys.exit("实验输入校验失败")
"""
_BOOTSTRAP = _STAGE + """
exec(compile(task["source"], "lab.py", "exec"), {"__name__": "__main__", "__file__": "lab.py"})
"""

_PROJECT = _STAGE + """
import stat, subprocess, tempfile
project = task["project"]
for name, source in project["files"].items():
    os.makedirs(os.path.dirname(name) or ".", exist_ok=True)
    with open(name, "xb") as f:
        f.write(source.encode("utf-8"))
cmd, entry = project["command"], project["entry"]
def invoke(argv):
    with tempfile.TemporaryFile() as capture:
        try:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=capture)
        except FileNotFoundError:
            print("镜像内找不到该命令所需的运行环境。", file=sys.stderr)
            sys.exit(127)
        capture.seek(0)
        data = capture.read(16385)
        if len(data) > 16384:
            sys.exit("实验日志超过 16 KiB，请精简输出")
        if result.returncode:
            sys.stderr.buffer.write(data)
            sys.exit(result.returncode if result.returncode > 0 else 128 - result.returncode)
        return data.decode("utf-8", "replace")
if cmd == "python":
    script = ('import os,runpy,sys; sys.argv.pop(0); '
              'sys.path[:0]=[os.path.dirname(os.path.abspath(sys.argv[0])),os.getcwd()]; '
              'runpy.run_path(sys.argv[0], run_name="__main__")')
    no_site = ["-S"] if sys.flags.no_site else []
    output = invoke([sys.executable, "-I", "-B", "-u", *no_site, "-c", script, entry])
elif cmd == "node":
    output = invoke(["node", "--", "./" + entry])
elif cmd in ("gcc", "g++"):
    suffixes = (".c",) if cmd == "gcc" else (".cpp", ".cc", ".cxx")
    units = ["./" + n for n in project["files"] if n.lower().endswith(suffixes)]
    binary = "/lab-bin/app"
    invoke([cmd, "-std=c17" if cmd == "gcc" else "-std=c++17", "-I.", *units, "-lm", "-o", binary])
    output = invoke([binary])
else:
    sys.exit("unsupported command")
artifacts = {}
remaining = 4 * 1024 * 1024
for name in project.get("outputs", []):
    try:
        with os.fdopen(os.open(name, os.O_NONBLOCK | os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= remaining:
                sys.exit("实验输出并非常规文件、为空或合计超过 4 MiB")
            data = f.read(remaining+1)
            if len(data) != info.st_size:
                sys.exit("实验输出仍在变化")
    except OSError:
        sys.exit("缺少实验输出文件 " + name)
    artifacts[name] = base64.b64encode(data).decode("ascii")
    remaining -= len(data)
print(json.dumps(dict(stdout=output, artifacts=artifacts, inputs=task["hashes"])))
"""


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        from homework_codex import Cancelled
        raise Cancelled()


def _wait(process, timeout, cancel):
    try:
        if cancel is None:
            return process.wait(timeout=timeout)
        end = time.monotonic() + timeout
        while True:
            _check_cancel(cancel)
            try:
                return process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                if time.monotonic() >= end:
                    raise
    except BaseException:
        process.kill()
        raise


def _capture(process, limit=_MAX_OUTPUT, *, timeout=30, cancel=None):
    def read(stream, n):
        data = stream.read(n + 1)
        if len(data) > n:
            process.kill()
        return data

    with ThreadPoolExecutor(max_workers=2) as readers:
        stdout = readers.submit(read, process.stdout, limit)
        stderr = readers.submit(read, process.stderr, _MAX_OUTPUT)
        code = _wait(process, timeout, cancel)
        return code, stdout.result(), stderr.result()


def _result(raw, project, hashes):
    # The container exit code comes exclusively from the process handle.
    # No field in model output or stdout can claim success or add files.
    data = json.loads(raw)
    if (not isinstance(data, dict) or set(data) != {"stdout", "artifacts", "inputs"}
            or not isinstance(data["stdout"], str) or len(data["stdout"].encode()) > _MAX_OUTPUT
            or not isinstance(data["artifacts"], dict) or data["inputs"] != hashes
            or set(data["artifacts"]) != set(project.get("outputs", []))):
        raise ValueError
    remaining = _MAX_ARTIFACTS
    artifacts = {}
    for name, value in data["artifacts"].items():
        body = base64.b64decode(value, validate=True)
        if not 0 < len(body) <= remaining:
            raise ValueError
        ext = Path(name).suffix.lower()
        if ext in _IMAGES:
            body = clean_image(body, _IMAGES[ext])
        else:
            content = body.decode("utf-8-sig")
            if not content.strip() or "\x00" in content:
                raise ValueError
            if ext == ".json":
                json.loads(content)
        remaining -= len(body)
        if remaining < 0:
            raise ValueError
        artifacts[name] = body
    return data["stdout"].strip(), artifacts


def _runtime_env(temp):
    # Never inherit host credentials, remote contexts, or proxy settings.
    keys = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE") if sys.platform == "win32" else (
        "PATH", "HOME", "XDG_RUNTIME_DIR")
    return dict({k: os.environ[k] for k in keys if k in os.environ}, DOCKER_CONFIG=temp)


def _run_container(prefix, image, script, payload, *, compiled=False, timeout=30, limit=_MAX_OUTPUT, cancel=None):
    _check_cancel(cancel)
    name = f"changke-lab-{uuid.uuid4().hex}"
    command = prefix + [
        "run", "--rm", "--name", name, "--pull=never", "--network=none", "--read-only",
        "--no-healthcheck", "--ulimit=fsize=67108864:67108864",
        "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=32", "--memory=512m", "--memory-swap=512m", "--cpus=1",
        "--ulimit=nofile=64:64", "--ulimit=core=0:0", "--log-driver=none",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777", "--workdir=/tmp",
        "--env=HOME=/tmp", "--env=MPLBACKEND=Agg", "--env=LANG=C.UTF-8",
        "--env=OPENBLAS_NUM_THREADS=1", "--env=OMP_NUM_THREADS=1",
    ]
    if prefix[1] == "--remote=false":
        command.extend(["--http-proxy=false", "--image-volume=ignore", "--read-only-tmpfs=false"])
    if sys.platform == "win32":
        command.append("--platform=linux")
    if compiled:
        command.append("--tmpfs=/lab-bin:rw,exec,nosuid,nodev,size=16m,mode=1777")
    command.extend(["-i", "--entrypoint=python3", image, "-I", "-B", "-u", "-c", script])
    with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryFile() as stdin:
        env = _runtime_env(temp)
        stdin.write(json.dumps(payload, ensure_ascii=False).encode())
        stdin.seek(0)
        try:
            with subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=temp, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
                return _capture(process, limit, timeout=timeout, cancel=cancel)
        finally:
            try:
                subprocess.run(prefix + ["rm", "--force", name], timeout=5, cwd=temp, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError):
                pass


def _execute(task, files, image, cancel=None):
    def failure(reason, *, attempted=False, code=None):
        return {"ok": False, "stdout": "", "error": reason, "attempted": attempted, "exit_code": code,
                "artifacts": {}}

    _check_cancel(cancel)
    config = lab_capabilities(image=image)
    if not config["ready"]:
        return failure(config["error"])
    project = task.get("project")
    try:
        if (not isinstance(files, dict) or len(files) > MAX_FILES
                or any(not safe_part(n) or Path(n).suffix.lower() not in DATA
                       or not isinstance(v, bytes) or not v for n, v in files.items())
                or len({n.casefold() for n in files}) != len(files)
                or sum(map(len, files.values())) > _MAX_DATA):
            raise ValueError("实验数据路径、数量或大小不符合要求。")
        if "project" in task:
            validate_project(project, files)
        elif (not isinstance(task["source"], str) or not task["source"].strip()
              or len(task["source"].encode()) > 65536):
            raise ValueError("实验源码为空或超过 64 KiB。")
    except UnicodeError:
        return failure("实验内容包含无效字符。")
    except ValueError as exc:
        return failure(str(exc))

    if config["image"] == "local-python":
        import homework_local_lab
        return homework_local_lab.execute(task, files, cancel=cancel)
    prefix = _runtime()
    if not prefix:
        return failure("未找到本机隔离环境。")
    limit = _PROJECT_REPLY_LIMIT if project else _MAX_OUTPUT
    hashes = {n: sha256(data).hexdigest() for n, data in files.items()}
    payload = dict(task, files={n: base64.b64encode(v).decode("ascii") for n, v in files.items()}, hashes=hashes)
    try:
        code, stdout, stderr = _run_container(
            prefix, config["image"], _PROJECT if project else _BOOTSTRAP, payload,
            compiled=bool(project and project["command"] in {"gcc", "g++"}), limit=limit, cancel=cancel)
    except subprocess.TimeoutExpired:
        return failure("实验超过 30 秒，已中止", attempted=True)
    except OSError:
        return failure("无法启动本机容器运行时。")
    if len(stdout) > limit or len(stderr) > _MAX_OUTPUT:
        return failure("实验日志或产物超限，已中止，请精简输出。", attempted=True, code=code)
    if code in (125, 126, 127):
        return failure(_missing_error(stderr), code=code)
    err = stderr.decode(errors="replace").strip()
    artifacts = {}
    if code == 0 and project:
        try:
            out, artifacts = _result(stdout, project, hashes)
        except Exception:
            return failure("实验输出、声明产物或输入校验不匹配。", attempted=True, code=code)
    else:
        out = "" if project else stdout.decode(errors="replace").strip()
    if code:
        err = f"实验退出码 {code}。{err}"
    elif not (out or artifacts):
        err = "未产生标准输出或声明的实验产物，无法核对实验结果。"
    return {"ok": code == 0 and bool(out or artifacts), "stdout": out, "error": err,
            "attempted": True, "exit_code": code, "artifacts": artifacts}


def run_lab(source: str, files: dict[str, bytes], *, image=None, cancel=None) -> dict:
    """Compatibility path for a single Python script."""
    return _execute({"source": source}, files, image, cancel=cancel)


def run_project(project: dict, files: dict[str, bytes], *, image=None, cancel=None) -> dict:
    """Execute a model-suggested project with a fixed command inside a local container only."""
    return _execute({"project": project}, files, image, cancel=cancel)
