"""Shared desktop release metadata. This module never loads the user's app config."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile


ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.8.0"
TAG = "v" + VERSION
SOURCE_PREFIX = "ChangkeFetch_" + VERSION
SOURCE = SOURCE_PREFIX + "_source.zip"
WINDOWS = f"ChangkeFetch_Setup_v{VERSION}.exe"
DESKTOP = (
    "LICENSE", "SECURITY.md", "docs/privacy.md",
    "gui/index.html", "gui/tasks.css", "gui/tasks.js", "gui/overview.js", "gui/overview.css",
    "gui/workspace.js", "gui/workspace.css", "gui/flow.js",
    "gui/annotations.js", "gui/annotations.css",
    "gui/skills.js", "gui/skills.css",
    "assets/icon.ico", "assets/icon.png", "assets/changke-fetch.desktop",
    *(f"assets/icon_{n}x{n}.png" for n in (16, 32, 48, 64, 128, 256)),
    "assets/high-score-lab-report/LICENSE", "assets/high-score-lab-report/SOURCE.md",
    "assets/high-score-lab-report/SKILL.md",
    "assets/high-score-lab-report/references/acceptance-checklist.md",
)


def regular(path: Path) -> Path:
    """Reject symlinks, reparse points, hard links and non-regular sources."""
    if not path.is_relative_to(ROOT) or path.resolve(strict=True) != path:
        raise ValueError(f"来源路径异常 {path.name}")
    for component in (path, *path.parents):
        if component == ROOT:
            break
        info = component.lstat()
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"来源目录含链接 {path.name}")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"禁止使用链接或特殊文件 {path.name}")
    return path


def desktop_data():
    # PyInstaller should not recursively include unreviewed local GUI assets.
    return [(str(regular(ROOT / name)), str(Path(name).parent)) for name in DESKTOP]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def checksums(paths: list[Path]) -> Path:
    """Only include named release artifacts, never the entire build directory."""
    out = paths[0].parent / "SHA256SUMS"
    body = "".join(f"{sha256(p)}  {p.name}\n" for p in sorted(paths))
    with out.open("x", encoding="ascii", newline="\n") as dest:
        dest.write(body)
    return out


def build_base() -> Path:
    return Path(os.environ.get("CHANGKE_BUILD_DIR") or ROOT / "build").resolve()


def stage(kind: str) -> Path:
    base = build_base()
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=base, prefix=f"package-{kind}-"))


def collect(platform: str) -> Path:
    """Stage checksummed files from a clean CI runner for artifact upload."""
    expected = {"windows": [(WINDOWS, "win")],
                "linux": [(f"changke-fetch_{VERSION}_amd64.deb", "linux"), (SOURCE, "source")]}
    files = []
    for name, kind in expected[platform]:
        matches = list(build_base().glob(f"package-{kind}-*/{name}"))
        if len(matches) != 1 or not matches[0].is_file() or matches[0].is_symlink():
            raise ValueError(f"需要唯一的构建产物 {name}")
        path = matches[0]
        declared = path.with_name("SHA256SUMS").read_text(encoding="ascii")
        if declared != f"{sha256(path)}  {name}\n":
            raise ValueError(f"校验失败 {name}")
        files.append(path)
    target = build_base() / "artifacts" / platform
    target.mkdir(parents=True, exist_ok=False)
    checksums([Path(shutil.copyfile(p, target / p.name)) for p in files])
    return target


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["version", "check-tag", "checksum", "collect", "homepage"])
    parser.add_argument("argument", nargs="?")
    args = parser.parse_args()
    if args.action == "version":
        print(VERSION)
    elif args.action == "check-tag":
        if os.environ.get("GITHUB_REF_NAME") != TAG:
            raise SystemExit(f"标签与当前版本不符，预计 {TAG}")
    elif args.action == "checksum":
        print(checksums([Path(args.argument)]))
    elif args.action == "collect":
        if args.argument not in ("linux", "windows"):
            parser.error("需指定 linux 或 windows")
        print(collect(args.argument))
    elif args.action == "homepage":
        slug = os.getenv("GITHUB_REPOSITORY", "")
        if re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", slug):
            print(f"Homepage: https://github.com/{slug}")


if __name__ == "__main__":
    main()
