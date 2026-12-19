"""Build and re-read a deterministic public source ZIP using an explicit allowlist."""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from release import DESKTOP, ROOT, SOURCE, SOURCE_PREFIX, checksums, regular, stage


# Only synthetic UI fixtures reviewed for distribution. Replace a digest after review.
SCREENSHOTS = {
    "docs/images/board.png": "ff540848a70daeb470d0b808bb4cd9f8e6dfcd69dfe007136c0523dad417d308",
    "docs/images/deepseek.png": "4d93dba14384bda36950561cb2e372260bc79abb893b664e0cda4880c706408c",
    "docs/images/download.png": "2e60bad326ec906f34fb450659bfb0b0f39a68b325d3bd655913e7c9f5d51743",
    "docs/images/files.png": "60faf6436a4f84277cf026c8da19983446622d9f34a8fc35d59573cc325ff1d4",
    "docs/images/login.png": "2be44363a65e2ce61bbfa9e3b52162b7a99f561336beb9406afbd6c56a3058e1",
    "docs/images/overview.png": "c54db8aece6a16c488b23dbc0123a3f50fad23b9480f525456c8bf56968e51b6",
}

FILES = (
    *DESKTOP, *SCREENSHOTS,
    "README.md", "CONTRIBUTING.md", "CHANGELOG.md", ".gitignore",
    "docs/platforms.md", "docs/gemini.md", "docs/manual-checklist.md", "docs/releasing.md",
    ".github/ISSUE_TEMPLATE/bug.yml", ".github/ISSUE_TEMPLATE/feature.yml",
    ".github/ISSUE_TEMPLATE/config.yml", ".github/pull_request_template.md",
    ".github/workflows/desktop.yml",
    "requirements.txt", "requirements-ci.txt",
    "changke-fetch.spec", "changke_fetch_win.spec",
    "scripts/build_deb.sh", "scripts/start_windows.bat", "scripts/build_windows.bat",
    "scripts/build_windows.py", "scripts/installer_nsis.nsi", "scripts/installer.iss",
    "scripts/build_launcher.nsi", "scripts/build_source.py", "scripts/release.py",
    "scripts/test_release.py",
    "auth.py", "config.py", "dashboard.py", "downloader.py", "gui_app.py", "gui_bridge.py",
    "main.py", "runner.py", "tronclass_client.py",
    "homework_ai.py", "homework_codex.py", "homework_codex_files.py", "homework_deepseek.py",
    "homework_engines.py", "homework_gemini.py", "homework_lab.py", "homework_lms.py",
    "homework_materials.py", "homework_models.py", "homework_service.py", "homework_skill.py",
    "homework_workflow.py",
    "tests/fixtures/gemini_offline.cjs",
    "tests/test_codex_cli.py", "tests/test_codex_files.py", "tests/test_codex_service.py",
    "tests/test_core.py", "tests/test_dashboard.py", "tests/test_download_desktop.py",
    "tests/test_download_integrity.py", "tests/test_engines.py",
    "tests/test_gemini_contract.py", "tests/test_homework_ai.py", "tests/test_homework_desktop.py",
    "tests/test_homework_gemini.py", "tests/test_homework_lab.py", "tests/test_homework_lms.py",
    "tests/test_homework_models.py", "tests/test_homework_workflow.py", "tests/test_materials.py",
    "tests/test_platforms.py", "tests/test_workbench_ui.py",
)

# Defense in depth for accidental pastes into otherwise public files.
PRIVATE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
    r"\b(?:sk-[\w-]{23,}|AIza[\w-]{30,}|gh[opsru]_[\w-]{30,}|github_pat_[\w-]{40,})|"
    r"(?i:\b(?:cookie|x-session-id|authorization)\s*:\s*(?:bearer\s+)?[A-Za-z0-9_/+=.-]{20,})|"
    r"(?i:[?&](?:signature|x-amz-signature|access_token|token|sign)=[^\s&\x22\x27]{18,})|"
    r"(?<!\w)(?:/[h]ome/[^/\s]+/|/[U]sers/[^/\s]+/|[a-zA-Z]:\\Users\\[^\\\s]+\\)"
)


def checked_bytes(name: str, data: bytes) -> bytes:
    if name in SCREENSHOTS:
        if sha256(data).hexdigest() != SCREENSHOTS[name]:
            raise ValueError(f"请先审核界面截图 {name}")
    elif not name.endswith((".png", ".ico")):
        text = data.decode("utf-8")
        if "\x00" in text or PRIVATE.search(text):
            raise ValueError(f"请检查可疑私密内容 {name}")
        if name.endswith(".bat"):
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    return data


def read_sources() -> dict[str, bytes]:
    if len(set(n.casefold() for n in FILES)) != len(FILES):
        raise ValueError("白名单包含重复文件名")
    contents = {}
    for name in sorted(FILES):
        path = regular(ROOT / name)
        if path.stat().st_size > 4 * 1024 * 1024:
            raise ValueError(f"源码包文件超过 4 MiB，请检查 {name}")
        contents[name] = checked_bytes(name, path.read_bytes())
    return contents


def check_tracked():
    # CI runs this on a clean checkout. No ignored or untracked files are opened.
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().strip("\0").split("\0")
    extras = set(tracked) - set(FILES)
    missing = set(FILES) - set(tracked)
    if extras or missing:
        raise SystemExit(f"Git 文件与源码包白名单不一致，清单外 {len(extras)} 项，未跟踪 {len(missing)} 项。")


def build(contents: dict[str, bytes]) -> Path:
    target = stage("source") / SOURCE
    with ZipFile(target, "x", compression=ZIP_DEFLATED) as archive:
        for name, data in sorted(contents.items()):
            info = ZipInfo(SOURCE_PREFIX + "/" + name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(target) as archive:
        if archive.namelist() != [SOURCE_PREFIX + "/" + name for name in sorted(contents)]:
            raise RuntimeError("源码压缩包目录不匹配")
        for name, data in contents.items():
            if archive.read(SOURCE_PREFIX + "/" + name) != data:
                raise RuntimeError(f"源码压缩包校验失败 {name}")
    checksums([target])
    return target


def main():
    parser = argparse.ArgumentParser(description="从已审核的白名单打包源码，不读取下载目录和用户配置。")
    parser.add_argument("--check", action="store_true", help="只检查白名单文件，不创建压缩包")
    parser.add_argument("--check-tracked", action="store_true", help="额外要求白名单与 Git 跟踪文件完全一致")
    args = parser.parse_args()
    if args.check_tracked:
        check_tracked()
    contents = read_sources()
    print(f"已检查 {len(contents)} 个白名单文件")
    if not args.check:
        print("已生成并复核", build(contents))


if __name__ == "__main__":
    main()
