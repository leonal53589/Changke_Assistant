"""Optional, single-shot Python lab runner. Never run generated code on the host."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

from homework_materials import archive_data


_MAX_OUTPUT = 16 * 1024
_MAX_DATA = 8 * 1024 * 1024
_DATA = {".csv", ".tsv", ".json", ".txt", ".npy", ".npz", ".xlsx", ".png", ".jpg", ".jpeg"}

# This constant is the -c argument of the interpreter INSIDE the container.
# No file from the host is mounted. All input travels via stdin.
_BOOTSTRAP = """
import base64, json, sys
task = json.load(sys.stdin)
for name, data in task["files"].items():
    with open(name, "xb") as f:
        f.write(base64.b64decode(data))
exec(compile(task["source"], "lab.py", "exec"), {"__name__": "__main__", "__file__": "lab.py"})
"""


def lab_inputs(materials: list[Path]) -> dict[str, bytes]:
    """Only assignment data or bounded ZIP members. The model cannot request host paths."""
    files = {}
    remaining = _MAX_DATA
    for path in materials:
        if (path.suffix.lower() not in _DATA or path.name.startswith(".")
                or not path.name.isprintable() or "\\" in path.name or path.name in files
                or path.is_symlink() or not path.is_file() or path.stat().st_size > remaining):
            continue
        with path.open("rb") as fp:
            data = fp.read(remaining + 1)
        if len(data) <= remaining:
            files[path.name] = data
            remaining -= len(data)
            if not remaining or len(files) >= 16:
                return files
    for path in materials:
        if path.suffix.lower() != ".zip":
            continue
        for name, data in archive_data(path, _DATA, remaining).items():
            if name in files or name.startswith("."):
                continue
            files[name] = data
            remaining -= len(data)
            if not remaining or len(files) >= 16:
                return files
    return files


def _capture(process) -> tuple[int, bytes, bytes]:
    def read(stream):
        data = stream.read(_MAX_OUTPUT + 1)
        if len(data) > _MAX_OUTPUT:
            process.kill()
        return data

    with ThreadPoolExecutor(max_workers=2) as readers:
        stdout = readers.submit(read, process.stdout)
        stderr = readers.submit(read, process.stderr)
        try:
            code = process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
        return code, stdout.result(), stderr.result()


def run_lab(source: str, files: dict[str, bytes]) -> dict:
    """Use only a preloaded, trusted local image. Failure leaves the experiment incomplete."""
    def failure(reason):
        return {"ok": False, "stdout": "", "error": reason}

    image = os.getenv("CHANGKE_LAB_IMAGE", "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/@:-]{0,254}", image):
        return failure("未配置有效的本地实验镜像")
    if sys.platform != "linux":
        return failure("隔离实验暂仅支持 Linux 本机容器")
    if not source.strip() or len(source.encode()) > 65536:
        return failure("实验源码为空或超过 64 KiB")
    engine = shutil.which("docker") or shutil.which("podman")
    if not engine:
        return failure("未找到 Docker 或 Podman，未运行实验")
    docker = Path(engine).name == "docker"
    prefix = [engine, "--host=unix:///var/run/docker.sock" if docker else "--remote=false"]
    name = f"changke-lab-{uuid.uuid4().hex}"
    command = prefix + [
        "run", "--rm", "--name", name, "--pull=never", "--network=none", "--read-only",
        "--no-healthcheck", "--ulimit=fsize=67108864:67108864",
        "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=32", "--memory=512m", "--memory-swap=512m", "--cpus=1",
        "--ulimit=nofile=64:64", "--ulimit=core=0:0", "--log-driver=none",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777", "--workdir=/tmp",
        "--env=HOME=/tmp", "--env=OPENBLAS_NUM_THREADS=1", "--env=OMP_NUM_THREADS=1",
    ]
    if not docker:
        command.extend(["--http-proxy=false", "--image-volume=ignore", "--read-only-tmpfs=false"])
    command.extend(["-i", "--entrypoint=python3", image, "-I", "-B", "-u", "-c", _BOOTSTRAP])
    with tempfile.TemporaryDirectory() as config, tempfile.TemporaryFile() as stdin:
        # Do not inherit remote contexts, credential helpers or Docker proxy settings.
        env = {k: os.environ[k] for k in ("PATH", "HOME", "XDG_RUNTIME_DIR") if k in os.environ}
        env["DOCKER_CONFIG"] = config
        stdin.write(json.dumps({"source": source, "files": {
            k: base64.b64encode(v).decode("ascii") for k, v in files.items()
        }}, ensure_ascii=False).encode())
        stdin.seek(0)
        try:
            with subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=env) as process:
                code, stdout, stderr = _capture(process)
            if max(len(stdout), len(stderr)) > _MAX_OUTPUT:
                return failure("实验日志超过 16 KiB，已中止，请精简输出")
            if code in (125, 126, 127):
                return failure("容器未能启动，请检查本地镜像、权限和 python3")
            out = stdout.decode(errors="replace").strip()
            err = stderr.decode(errors="replace").strip()
            if code:
                err = f"实验退出码 {code}。{err}"
            elif not out:
                err = f"未产生标准输出，无法核对实验结果。{err}"
            return {"ok": code == 0 and bool(out), "stdout": out, "error": err}
        except subprocess.TimeoutExpired:
            return failure("实验超过 30 秒，已中止")
        except OSError:
            return failure("无法启动本机容器运行时")
        finally:
            # Killing a container client on timeout may leave its process alive.
            try:
                subprocess.run(prefix + ["rm", "--force", name], timeout=5, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                pass
