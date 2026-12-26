"""Desktop launcher. --check-runtime performs a local, non-GUI packaging check."""
import argparse
import multiprocessing
import os
from pathlib import Path
import platform
import sys


def _streams():
    # pythonw and the windowed PyInstaller bootloader may have no standard streams.
    if sys.platform == "win32":
        for name in ("stdout", "stderr"):
            stream = getattr(sys, name)
            if stream is None:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            elif hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")


def _check_runtime(base: Path):
    """Exercise the installed Python modules and native assets without login or a display."""
    import tempfile
    import docx
    import webview
    import playwright
    from lxml import html
    from reportlab.pdfgen.canvas import Canvas
    from homework_materials import _read
    from homework_skill import guidance

    page = base / "gui/index.html"
    driver = Path(playwright.__file__).parent / "driver"
    required = [page, base / "assets/icon.png", driver / "package/cli.js",
                driver / ("node.exe" if sys.platform == "win32" else "node")]
    document = html.fromstring(page.read_text(encoding="utf-8"))
    for link in document.xpath("//script/@src | //link[@rel='stylesheet']/@href"):
        if ":" not in link and not link.startswith("/"):
            required.append(page.parent / link.split("?")[0])
    guidance()
    if getattr(sys, "frozen", False):
        if not list((base / "webview/js").rglob("*.js")):
            raise RuntimeError("缺少 pywebview 的 JavaScript 资源。")
    if sys.platform == "win32":
        import clr
        import pypdf
        lib = Path(webview.__file__).parent / "lib"
        required.extend([lib / "Microsoft.Web.WebView2.Core.dll", lib / "Microsoft.Web.WebView2.WinForms.dll"])
        if not list(lib.rglob("WebView2Loader.dll")):
            raise RuntimeError("缺少 WebView2 加载器。")
    elif sys.platform.startswith("linux"):
        import gi
        gi.require_version("Gtk", "3.0")
        try:
            gi.require_version("WebKit2", "4.1")
        except ValueError:
            gi.require_version("WebKit2", "4.0")
        from gi.repository import WebKit2
        WebKit2.get_major_version()
    for path in required:
        if not path.is_file():
            raise RuntimeError(f"缺少运行文件 {path.name}")
    with tempfile.TemporaryDirectory(prefix="changke-check-") as tmp:
        # Import the complete backend against disposable paths, without constructing a session.
        os.environ["CHANGKE_DATA_DIR"] = str(Path(tmp) / "config")
        os.environ["CHANGKE_DOWNLOAD_DIR"] = str(Path(tmp) / "files")
        from gui_bridge import JSApi
        # Import optional backends without probing accounts, daemons or external CLIs.
        import homework_antigravity
        import homework_environment
        import homework_local_lab
        import homework_usage
        import homework_verify
        rule = homework_verify.infer({"title": "Python 实验计算平均值"}, {"x.csv": b"x\n1\n3\n"})
        if (not homework_antigravity.catalog()[0] or not rule or
                homework_verify.compare(rule, b"x\n1\n3\n", {"stdout": 'CHANGKE_METRICS {"mean":2}'})
                or homework_usage.summary(Path(tmp).resolve())["calls"]):
            raise RuntimeError("无法加载模型或实验验证模块。")

        pdf = Path(tmp) / "学生 测试.pdf"
        canvas = Canvas(str(pdf))
        canvas.drawString(30, 30, "Changke PDF")
        canvas.save()
        if "Changke PDF" not in _read(pdf, ".pdf"):
            raise RuntimeError("无法读取 PDF 正文。")
        from homework_workspace import _pdf
        if not _pdf(pdf.read_bytes(), 1).get("image"):
            raise RuntimeError("内置 PDF 页面预览不可用。")
        docx.Document().save(Path(tmp) / "报告.docx")
    print("本地运行依赖检查通过。")


def _require_webview2():
    from webview.platforms import winforms
    if winforms.renderer != "edgechromium":
        raise RuntimeError("需要 Microsoft Edge WebView2 运行时。请安装后重新启动。")


def main():
    _streams()
    if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):
        # System browsers, xdg-open and Poppler must not load the bundle's shared libraries.
        original = os.environ.pop("LD_LIBRARY_PATH_ORIG", "")
        os.environ.pop("LD_LIBRARY_PATH", None)
        if original:
            os.environ["LD_LIBRARY_PATH"] = original
    parser = argparse.ArgumentParser(description="荔园畅课助手")
    parser.add_argument("--live-submit", action="store_true", help="仅本次启动允许学生主动提交本人的作业，默认仅打开畅课网页")
    parser.add_argument("--check-runtime", action="store_true", help="离线检查打包依赖并退出，不打开窗口")
    args = parser.parse_args()
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    if args.check_runtime:
        try:
            return _check_runtime(base)
        except Exception as exc:
            # A windowed executable must not open a traceback dialog during CI.
            print(f"运行依赖检查失败 {exc}", file=sys.stderr)
            raise SystemExit(1) from exc

    import webview
    from gui_bridge import JSApi

    index_html = base / "gui" / "index.html"
    if not index_html.is_file():
        raise FileNotFoundError(f"未找到界面文件 {index_html}")
    system = platform.system()
    if system == "Windows":
        try:
            _require_webview2()
        except Exception as exc:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, "请安装或修复 Microsoft Edge WebView2 运行时和 .NET Framework 4.8 后重新启动。",
                "荔园畅课助手", 0x10)
            raise SystemExit(1) from exc
    api = JSApi(live=args.live_submit)
    window = webview.create_window(
        title="荔园畅课助手 · 待办作业与资料下载",
        url=index_html.as_uri(), js_api=api,
        width=1120, height=740, min_size=(960, 620), text_select=True,
    )
    api._set_window(window)
    try:
        webview.start(debug=False, gui={"Linux": "gtk", "Windows": "edgechromium"}.get(system))
    finally:
        if api._homework:
            api._homework.close()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
