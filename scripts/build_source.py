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
    "docs/images/skills.png": "826358dc85d7ee187815cb578078f75d0215a0f6d1ccfe1f9fd21a24537722e4",
    "docs/images/skill-install.png": "3b9eac233cfaef8267da016f93e1946a05f81492f2e44b0b7394de3c1b0646ae",
    "docs/images/annotations.png": "9f111ae5b42cdd2a0491863dda248e2c4100bdb142d925f990c5994318dd46cd",
    "docs/images/annotation-review.png": "2fce9f8c094d871d73161df01b75c2775f0f5a8a1cf8e9019378e30f7fcb0b76",
    "docs/images/board.png": "20aa109dd2161b4afeba71d67fd216934a15b4385ac18c2d38d1bcf2d2036cb7",
    "docs/images/deepseek.png": "7079260de2af80304c2513f501b1dbfd1da48d08b6e46aae724252e4c4898f73",
    "docs/images/download.png": "670c8b316b9d27b15cc730491fffba4084154ddb75b955ed918a5442989c551e",
    "docs/images/files.png": "6b2496b7a6cda6c7991920a2b926ac2091f3be6756e073dec5e477a2ec1a08a0",
    "docs/images/runs.png": "4e67a966b9bd847335db2b03e9b4628890a96734b5a766181f2af5969b05718c",
    "docs/images/policies.png": "11c10ba3cd838581998472e611697ae28d2292ceebc61628a06f2fd4d5264271",
    "docs/images/delivery.png": "a0c6cb2c35236075e2763f1244e06984f616011ed52e1aaccd06b93463c091d9",
    "docs/images/login.png": "f712b5e97814b56c189c828e76639d6a377f66734dbf5251b92305fbe6dcc13b",
    "docs/images/overview.png": "2d8fd7c3a1c3b1ec14b99851f3c5e66488ccb4c3af68717ee2e9f0225d968532",
}

FILES = (
    *DESKTOP, *SCREENSHOTS,
    "README.md", "CONTRIBUTING.md", "CHANGELOG.md", ".gitignore",
    "docs/verification.md", "docs/usage.md", "docs/local-python.md", "docs/antigravity.md",
    "docs/cli.md", "docs/lab.md", "docs/vision.md",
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
    "homework_verify.py", "homework_usage.py", "homework_local_lab.py", "homework_environment.py",
    "homework_antigravity.py", "homework_classification.py",
    "homework_annotations.py", "homework_revision_doc.py",
    "homework_skill_library.py", "homework_skill_sources.py",
    "homework_ai.py", "homework_codex.py", "homework_codex_files.py", "homework_deepseek.py",
    "homework_engines.py", "homework_gemini.py", "homework_lab.py", "homework_lms.py",
    "homework_inputs.py", "homework_jobs.py", "homework_steps.py", "homework_vision.py",
    "homework_materials.py", "homework_models.py", "homework_service.py", "homework_skill.py",
    "homework_workflow.py", "homework_workspace.py", "homework_preferences.py", "homework_evidence.py",
    "tests/fixtures/gemini_offline.cjs",
    "tests/test_codex_cli.py", "tests/test_codex_files.py", "tests/test_codex_service.py",
    "tests/test_core.py", "tests/test_dashboard.py", "tests/test_download_desktop.py",
    "tests/test_download_integrity.py", "tests/test_engines.py",
    "tests/test_gemini_contract.py", "tests/test_homework_ai.py", "tests/test_homework_desktop.py",
    "tests/test_homework_gemini.py", "tests/test_homework_lab.py", "tests/test_homework_lms.py",
    "tests/test_homework_models.py", "tests/test_homework_workflow.py", "tests/test_materials.py",
    "tests/test_platforms.py", "tests/test_workbench_ui.py", "tests/test_evidence.py",
    "tests/test_pipeline.py", "tests/test_cli_jobs.py", "tests/test_project_steps.py",
    "tests/test_classification.py", "tests/test_verification.py", "tests/test_usage.py", "tests/test_local_lab.py",
    "tests/test_antigravity.py", "tests/test_environment.py", "tests/test_codex_replay.py",
    "tests/test_inputs.py", "tests/test_vision.py",
    "tests/test_workspace.py", "tests/test_student_flow.py",
    "tests/test_annotations.py", "tests/test_revision_doc.py", "tests/test_annotation_engines.py",
    "tests/test_annotation_ui.py",
    "tests/test_skills.py", "tests/test_skill_sources.py", "tests/test_skills_ui.py",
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
