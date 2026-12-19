"""
Authentication module for Shenzhen University TronClass (深圳大学荔园畅课)
Handles interactive CAS SSO login via Chrome, session persistence and verification.
"""
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
import requests
from playwright.sync_api import Error as PlaywrightError, sync_playwright

from config import (
    BASE_URL,
    LOGIN_PAGE_URL,
    AUTH_STATE_FILE,
    DEFAULT_HEADERS,
    REQUEST_TIMEOUT,
    get_chrome_executable,
)

logger = logging.getLogger("ChangkeAuth")


class CampusSession(requests.Session):
    """平台的自定义认证头不应被转发到外部附件站点或重定向目标。"""

    def send(self, request, **kwargs):
        if not request.url.startswith(BASE_URL + "/"):
            request.headers.pop("X-SESSION-ID", None)
        return super().send(request, **kwargs)


def create_base_session() -> requests.Session:
    """创建配置好默认头部的 requests.Session"""
    session = CampusSession()
    session.headers.update(DEFAULT_HEADERS)
    return session


def load_session_from_file(auth_file: Path = AUTH_STATE_FILE) -> requests.Session | None:
    """从本地保存的 storage_state.json 文件还原 requests.Session"""
    if not auth_file.exists():
        return None

    try:
        with open(auth_file, "r", encoding="utf-8") as f:
            data = json.load(f)

        return session_from_cookies(data.get("cookies", []))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        logger.warning("读取本地登录记录失败，请重新认证。")
        return None


def session_from_cookies(cookies):
    session = create_base_session()
    session_id_val = None

    for c in cookies:
        if c.get("domain", "").lstrip(".") not in ("lms.szu.edu.cn", "szu.edu.cn"):
            continue
        session.cookies.set(
            name=c["name"],
            value=c["value"],
            domain=c.get("domain", "lms.szu.edu.cn"),
            path=c.get("path", "/"),
            secure=True,
        )
        if c["name"] == "session" and c["domain"].lstrip(".") == "lms.szu.edu.cn":
            session_id_val = c["value"]

    # 同步注入 X-SESSION-ID 头部以适配 TronClass API
    if session_id_val:
        session.headers.update({"X-SESSION-ID": session_id_val})

    return session

def verify_session(session: requests.Session) -> tuple[bool, dict | None]:
    """
    探针测试当前 Session 是否有效。
    未登录时平台会 302 重定向至 identity.szu.edu.cn，有效时返回 200 JSON。
    """
    test_urls = [
        f"{BASE_URL}/api/profile",
        f"{BASE_URL}/api/users/current",
        f"{BASE_URL}/api/courses",
    ]

    for url in test_urls:
        try:
            resp = session.get(url, allow_redirects=False, timeout=REQUEST_TIMEOUT)
            # 若返回 200 且响应体为 JSON，表明会话有效
            if resp.status_code == 200 and "application/json" in resp.headers.get("Content-Type", ""):
                try:
                    data = resp.json()
                    if isinstance(data, dict) and (data.get("id") or "courses" in data):
                        return True, data
                except Exception:
                    pass
        except Exception:
            continue

    return False, None


def _launch_browser(chromium):
    executable = get_chrome_executable()
    options = {"headless": False}
    if executable:
        options["executable_path"] = executable
    elif sys.platform == "win32":
        options["channel"] = "msedge"
    try:
        return chromium.launch(**options)
    except PlaywrightError:
        if len(options) > 1:
            try:
                return chromium.launch(headless=False)
            except PlaywrightError:
                pass
        raise RuntimeError("无法启动登录浏览器，请安装 Chrome、Edge 或 Chromium，并检查桌面环境。") from None


def login_interactively(auth_file: Path | None = AUTH_STATE_FILE) -> requests.Session:
    """
    通过原生 Google Chrome 唤起深圳大学统一身份认证页面，
    用户在浏览器界面完成登录，登录成功自动拦截存储会话状态。
    """
    print("\n" + "=" * 68)
    print("【深圳大学统一身份认证登录】")
    print("正在启动浏览器窗口，直达荔园畅课登录入口...")
    print("请在弹出的浏览器界面中输入校园卡号与密码（或扫码）进行统一身份认证。")
    print("登录成功并重定向回荔园畅课后，程序将自动捕获登录凭证并继续执行。")
    print("=" * 68 + "\n")

    with sync_playwright() as p:
        browser = _launch_browser(p.chromium)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()

        # 访问登录入口
        page.goto(LOGIN_PAGE_URL, timeout=60000)

        # 循环等待用户登录成功重定向回 lms.szu.edu.cn
        max_wait_seconds = 300  # 给予 5 分钟充分的登录与短信验证时间
        start_time = time.time()
        logged_in = False

        while time.time() - start_time < max_wait_seconds:
            current_url = page.url
            # 当 URL 在 lms.szu.edu.cn 且不再处于 authserver 或登录重定向页面
            if current_url.startswith(BASE_URL + "/") and urlsplit(current_url).path.startswith(("/user/", "/course/")):
                cookies = context.cookies(BASE_URL)
                if any(c["name"] == "session" for c in cookies):
                    session = session_from_cookies(cookies)
                    if verify_session(session)[0]:
                        if auth_file is not None:
                            auth_file.parent.mkdir(parents=True, exist_ok=True)
                            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=auth_file.parent,
                                                             suffix=".tmp", delete=False) as temp:
                                try:
                                    json.dump({"cookies": cookies, "origins": []}, temp)
                                    temp.close()
                                    os.replace(temp.name, auth_file)
                                finally:
                                    temp.close()
                                    Path(temp.name).unlink(missing_ok=True)
                        logged_in = True
                        break
                    session.close()

            page.wait_for_timeout(1000)

        if not logged_in:
            browser.close()
            raise TimeoutError("登录超时（5分钟未检测到成功登录），请重新运行程序尝试登录。")

        print("[OK] 登录成功。" if auth_file is not None else "[OK] 已临时登录，本次会话不会保存。")
        browser.close()

    return session


def get_authenticated_session(force_relogin: bool = False, auth_file: Path | None = AUTH_STATE_FILE) -> requests.Session:
    """
    统一入口：获取已认证的 Session。
    优先复用本地持久化的会话；若会话过期或要求强制重新登录，则唤起交互式登录。
    """
    if not force_relogin and auth_file is not None and auth_file.exists():
        session = load_session_from_file(auth_file)
        if session:
            valid, _ = verify_session(session)
            if valid:
                print("[OK] 已复用本机登录状态。")
                return session
            else:
                session.close()
                print("! 本地登录会话已失效（过期），准备唤起登录界面...")

    return login_interactively(auth_file)
