"""Build one isolated PyInstaller directory and optionally an NSIS setup."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from release import ROOT, VERSION, WINDOWS, checksums, stage as new_stage


def uninstall_manifest(app: Path, target: Path):
    # Only remove files that shipped with this version, leaving local user files intact.
    entries = sorted(app.rglob("*"), key=lambda p: len(p.parts), reverse=True)
    with target.open("w", encoding="utf-8-sig") as stream:
        for path in entries:
            name = str(path.relative_to(app)).replace("$", "$$")
            operation = "RMDir" if path.is_dir() else "Delete"
            stream.write(f'{operation} "$INSTDIR\\{name}"\n')


def main():
    if sys.platform != "win32":
        raise SystemExit("请在 Windows 下运行此脚本。")
    stage = new_stage("win")
    (stage / "version.iss").write_text(f'#define MyAppVersion "{VERSION}"\n', encoding="ascii")
    print("构建目录", stage, flush=True)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--distpath", stage / "dist",
                    "--workpath", stage / "work", ROOT / "changke_fetch_win.spec"], cwd=ROOT, check=True)
    app = stage / "dist/ChangkeFetch"
    exe = app / "ChangkeFetch.exe"
    isolated = dict(os.environ, CHANGKE_DATA_DIR=str(stage / "check/data"),
                    CHANGKE_DOWNLOAD_DIR=str(stage / "check/files"))
    subprocess.run([exe, "--check-runtime"], cwd=stage, timeout=90, env=isolated, check=True)
    print("已验证桌面程序", exe, flush=True)
    compiler = shutil.which("makensis.exe")
    if not compiler:
        for var in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.getenv(var):
                path = Path(os.environ[var]) / "NSIS/makensis.exe"
                if path.is_file():
                    compiler = str(path)
                    break
    if not compiler:
        print("未检测到 NSIS，已生成独立目录。请保留整个 ChangkeFetch 目录。")
        return
    uninstall_manifest(app, stage / "uninstall.nsh")
    subprocess.run([compiler, "/INPUTCHARSET", "UTF8", f"/DSTAGE={stage}", f"/DVERSION={VERSION}",
                    ROOT / "scripts/installer_nsis.nsi"], cwd=ROOT, check=True)
    checksums([stage / WINDOWS])
    print("已生成安装包", stage)


if __name__ == "__main__":
    main()
