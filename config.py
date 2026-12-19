"""
Configuration module for Changke_Fetch (深圳大学荔园畅课资料拉取软件)
"""
import os
import stat
import sys
import tempfile
from pathlib import Path

# 平台基础配置
BASE_URL = "https://lms.szu.edu.cn"
LOGIN_PAGE_URL = f"{BASE_URL}/user/index#/"
COURSES_PAGE_URL = f"{BASE_URL}/user/courses#/"

# 判断是否处于 PyInstaller 打包环境
IS_FROZEN = getattr(sys, "frozen", False)
PROJECT_ROOT = Path(__file__).parent.resolve()


def canonical_directory(path: Path) -> Path:
    """Permit Windows short directory names without following links or junctions."""
    path = Path(path).absolute()
    if ".." in path.parts:
        raise ValueError("资料目录不允许包含上级路径。")
    resolved = path.resolve()
    if path == resolved:
        return resolved
    if os.name != "nt":
        raise ValueError("资料目录存在符号链接。")
    # Windows TEMP can contain an 8.3 alias such as RUNNER~1. Inspect the
    # original components, since resolve() has already followed any links.
    for part in (*reversed(path.parents), path):
        try:
            attrs = part.lstat().st_file_attributes
        except FileNotFoundError:
            break
        if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("资料目录存在符号链接或目录联接。")
    return resolved


def is_directory_writable(p: Path) -> bool:
    """检测目录是否对当前用户拥有完全写入权限"""
    try:
        if not p.exists():
            p.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix=".perm_", dir=p):
            pass
        return True
    except Exception:
        return False

def get_app_data_dir() -> Path:
    """获取用户级配置与凭证持久化目录，彻底杜绝系统只读目录权限问题"""
    # 1. 显式环境变量优先
    if os.environ.get("CHANGKE_DATA_DIR"):
        d = Path(os.environ["CHANGKE_DATA_DIR"]).expanduser().resolve()
        d.mkdir(parents=True, exist_ok=True)
        return d

    # 2. 检查是否在只读系统路径下（如 /opt/changke-fetch, /usr, Program Files）
    root_str = str(PROJECT_ROOT)
    exe_str = str(Path(sys.executable).resolve())
    is_system_install = any(
        root_str.startswith(prefix) or exe_str.startswith(prefix)
        for prefix in ["/opt", "/usr", "/etc", "C:\\Program Files", "C:\\Program Files (x86)"]
    )

    # 3. 如果不是系统安装目录，且当前目录对当前普通用户可写（源码开发环境或便携版），可存本地
    if not IS_FROZEN and not is_system_install and is_directory_writable(PROJECT_ROOT):
        return PROJECT_ROOT

    # 4. 系统安装版（包括 Linux deb 安装至 /opt/ 以及 Windows 安装至系统目录）：
    # 严格写入当前普通用户的个人配置目录，杜绝 [Errno 13] 权限不够
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        d = base / "ChangkeFetch"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        d = base / "changke-fetch"

    d.mkdir(parents=True, exist_ok=True)
    return d

APP_DATA_DIR = get_app_data_dir()

def _legacy_roots():
    yield PROJECT_ROOT
    if IS_FROZEN and os.name == "nt":
        # Older NSIS installers used an embedded Python with sources in app/.
        yield Path(sys.executable).resolve().parent / "app"

def get_auth_state_file() -> Path:
    """获取登录认证存储文件路径"""
    user_file = APP_DATA_DIR / ".auth_state.json"
    if user_file.exists() or os.environ.get("CHANGKE_DATA_DIR"):
        return user_file

    for root in _legacy_roots():
        local_file = root / ".auth_state.json"
        if local_file.is_file() and is_directory_writable(root):
            return local_file

    return user_file

AUTH_STATE_FILE = get_auth_state_file()

def get_default_download_dir() -> Path:
    """获取默认下载目录，确保任何用户均有写入权限"""
    if os.environ.get("CHANGKE_DOWNLOAD_DIR"):
        directory = Path(os.environ["CHANGKE_DOWNLOAD_DIR"]).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
        return directory
    root_str = str(PROJECT_ROOT)
    is_system_install = any(
        root_str.startswith(prefix) for prefix in ["/opt", "/usr", "/etc", "C:\\Program Files"]
    )
    if not is_system_install:
        for root in _legacy_roots():
            directory = root / "downloads"
            if directory.is_dir() and is_directory_writable(directory):
                return directory

    user_downloads = Path.home() / "Downloads"
    if user_downloads.exists() and is_directory_writable(user_downloads):
        d = user_downloads / "荔园畅课下载"
        d.mkdir(parents=True, exist_ok=True)
        return d

    d = Path.home() / "Changke_Downloads"
    d.mkdir(parents=True, exist_ok=True)
    return d

DEFAULT_DOWNLOAD_DIR = get_default_download_dir()
MANIFEST_FILENAME = ".download_manifest.json"

# 请求头配置
_BROWSER_OS = "Windows NT 10.0; Win64; x64" if sys.platform == "win32" else "X11; Linux x86_64"
DEFAULT_HEADERS = {
    "User-Agent": (
        f"Mozilla/5.0 ({_BROWSER_OS}) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": BASE_URL,
}

# 网络超时与下载重试配置
REQUEST_TIMEOUT = 30  # API 常规请求超时（秒）
DOWNLOAD_TIMEOUT = (15, 180)  # 大文件下载超时: 15秒连接超时，180秒流读取超时
DOWNLOAD_CHUNK_SIZE = 128 * 1024  # 128 KB
MAX_RETRIES = 3  # 单个文件默认重试次数
RETRY_BACKOFF = 3  # 重试等待基础间隔（秒）

# Playwright 浏览器执行路径（优先使用系统原生 Chrome / Chromium / Edge）
SYSTEM_CHROME_PATHS = [
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/snap/bin/chromium",
    "/usr/bin/microsoft-edge",
    "/usr/bin/microsoft-edge-stable",
]

def get_chrome_executable() -> str | None:
    """查找系统中可用的 Chrome / Edge / Chromium 路径"""
    import sys
    if sys.platform.startswith("win"):
        win_candidates = [
            os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
            os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
            os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
            os.path.expandvars(r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe"),
        ]
        for p in win_candidates:
            if os.path.isabs(p) and os.path.isfile(p):
                return p
        return None

    for p in SYSTEM_CHROME_PATHS:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None
