"""
GUI Bridge module for Changke_Fetch
Provides two-way RPC methods between HTML5 UI and Python backend via pywebview.
"""
import json
import logging
import os
import platform
import subprocess
import secrets
import threading
import webbrowser
from datetime import datetime
import time
from pathlib import Path
import webview

import homework_workspace as workspace
from auth import get_authenticated_session, load_session_from_file, verify_session
from config import AUTH_STATE_FILE, BASE_URL, DEFAULT_DOWNLOAD_DIR
from dashboard import Reminders, calendar_bytes, diagnostics, enrich
from downloader import Downloader
from homework_service import HomeworkService
import homework_skill_library
from homework_workflow import message
from homework_lms import CST, HomeworkLMS
from tronclass_client import Course, TronClassClient

logger = logging.getLogger("GUIBridge")


class JSApi:
    """供前端调用的 JavaScript API 接口对象"""

    def __init__(self, *, live=False):
        self._live = live
        self._homework = None
        self._window: webview.Window | None = None
        self._session = None
        self._client: TronClassClient | None = None
        self.cached_courses: list[Course] = []
        self._download_thread: threading.Thread | None = None
        self._download_cancel = threading.Event()
        self._download_lock = threading.Lock()
        self._scanning = False
        self._preview = {}
        self._preview_directory = None
        self._account = None
        self._reminders = None
        self._folders = {DEFAULT_DOWNLOAD_DIR.resolve()}

    def _connect(self, session, user_info):
        account = user_info.get("id") if isinstance(user_info, dict) else None
        service = HomeworkService(session, account or HomeworkLMS(session).account(), live=self._live)
        if self._homework:
            self._homework.close()
        if self._session is not None and self._session is not session:
            self._session.close()
        self._account = service.workflow.account
        self._reminders = Reminders(service.workflow.root)
        self._preview.clear()
        self._folders = {DEFAULT_DOWNLOAD_DIR.resolve(), service.workflow.root}
        self._session = session
        self._client = TronClassClient(session)
        self.cached_courses = []
        self._homework = service
        service.start()

    def homework_state(self):
        if not self._homework:
            raise PermissionError("请先登录。")
        service = self._homework
        reminders = self._reminders
        state = service.state()
        now = datetime.now(CST)
        enrich(state["tasks"], now)
        state["today"] = now.date().isoformat()
        if reminders:
            reminders.check(state, now)
        return state

    def set_reminders(self, enabled):
        if not self._reminders:
            return False
        try:
            self._reminders.enable(enabled)
            return True
        except (OSError, ValueError, TimeoutError):
            return False

    def _export(self, filename, content):
        if not self._window:
            return False
        kind = webview.FileDialog.SAVE if hasattr(webview, "FileDialog") else webview.SAVE_DIALOG
        extension = Path(filename).suffix
        result = self._window.create_file_dialog(kind, save_filename=filename,
                                                 file_types=(f"文件 (*{extension})",))
        if not result:
            return False
        target = Path(result if isinstance(result, str) else result[0])
        if target.suffix.lower() != extension:
            target = target.with_name(target.name + extension)
        # Never overwrite an existing calendar, even after adding the extension.
        with target.open("xb") as f:
            f.write(content)
        return True

    def export_calendar(self):
        if not self._homework:
            return {"error": "请先登录。"}
        try:
            data, count = calendar_bytes(self._homework.state()["tasks"], self._account)
            saved = self._export(datetime.now(CST).strftime("畅课日历-%Y%m%d-%H%M%S.ics"), data)
            return {"count": count if saved else 0}
        except ValueError as exc:
            return {"error": str(exc)}
        except Exception:
            return {"error": "导出失败，请选择可写目录和未使用的文件名。"}

    def export_diagnostics(self):
        try:
            return self._export(datetime.now(CST).strftime("运行环境-%Y%m%d-%H%M%S.json"), diagnostics().encode())
        except Exception:
            return False

    def open_course(self, course_id, category="homework"):
        if not self._homework or type(course_id) is not int or course_id <= 0:
            return False
        if not (any(c.course_id == course_id for c in self.cached_courses) or
                any(t["id"].startswith(f"{course_id}-") for t in self._homework.state()["tasks"])):
            return False
        link = f"{BASE_URL}/course/{course_id}/"
        return webbrowser.open(link + ("homework#/" if category == "homework" else ""))

    def _in_use(self):
        return self._scanning or (self._download_thread and self._download_thread.is_alive()) or (
            self._homework and self._homework.state()["busy"])

    def logout(self):
        with self._download_lock:
            if self._in_use():
                return {"error": "请先停止下载或等待当前操作结束。"}
            try:
                AUTH_STATE_FILE.unlink(missing_ok=True)
            except OSError:
                return {"error": "未能清除本机登录记录，请检查文件权限。"}
            if self._homework:
                self._homework.close()
            if self._session:
                self._session.cookies.clear()
                self._session.close()
            self._homework = self._reminders = self._session = self._account = self._client = None
            self.cached_courses.clear()
            self._preview.clear()
            self._folders = {DEFAULT_DOWNLOAD_DIR.resolve()}
            return {"success": True}

    def homework_action(self, action, task_id, version, feedback):
        if not self._homework:
            return {"success": False, "error": "请先登录。"}
        if action == "import_files":
            return {"success": False, "error": "请通过系统文件选择器导入。"}
        return self._homework.action(action, task_id, version, feedback)

    def _account_call(self, method, *args):
        service = self._homework
        if not service:
            return {"success": False, "error": "请先登录。"}
        try:
            result = method(service, *args)
            if service is not self._homework:
                return {"success": False, "error": "登录账号已变化，请重新选择。"}
            return result
        except homework_skill_library.Stale as exc:
            return {"success": False, "error": str(exc), "stale": True}
        except Exception as exc:
            return {"success": False, "error": message(exc)}

    def homework_skills(self):
        return self._account_call(HomeworkService.skills)

    def homework_skill_preview(self, revision, kind, value):
        def choose(folder):
            if not self._window:
                raise ValueError("请在桌面端选择文件。")
            if hasattr(webview, "FileDialog"):
                dialog = webview.FileDialog.FOLDER if folder else webview.FileDialog.OPEN
            else:
                dialog = webview.FOLDER_DIALOG if folder else webview.OPEN_DIALOG
            selected = self._window.create_file_dialog(dialog, allow_multiple=False)
            if selected:
                return Path(selected if isinstance(selected, str) else selected[0])
        return self._account_call(HomeworkService.skill_preview, revision, kind, value, choose)

    def homework_skill_change(self, revision, action, payload):
        return self._account_call(HomeworkService.skill_change, revision, action, payload)

    def homework_annotation_document(self, task_id, version, index=-1, member=""):
        return self._account_call(HomeworkService.annotation_document, task_id, version, index, member)

    def homework_suggest(self, task_id, version, payload):
        return self._account_call(HomeworkService.suggest, task_id, version, payload)

    def homework_accept_annotations(self, task_id, version, token, ids):
        return self._account_call(HomeworkService.accept_annotations, task_id, version, token, ids)

    def homework_import(self, task_id, version, kind):
        """Only the native dialog can grant access to files outside an assignment."""
        service = self._homework
        if not service or not self._window:
            return {"success": False, "error": "请先在桌面端登录。"}
        if kind not in ("personal", "project", "final"):
            return {"success": False, "error": "请选择有效的导入类型。"}
        try:
            workspace.current_task(service.workflow, task_id, version)
            folder = kind == "project"
            if hasattr(webview, "FileDialog"):
                dialog = webview.FileDialog.FOLDER if folder else webview.FileDialog.OPEN
            else:
                dialog = webview.FOLDER_DIALOG if folder else webview.OPEN_DIALOG
            result = self._window.create_file_dialog(dialog, allow_multiple=not folder)
            if not result:
                return {"success": False, "cancelled": True}
            if service is not self._homework:
                return {"success": False, "error": "登录账号已变化，请重新选择。"}
            workspace.current_task(service.workflow, task_id, version)
            paths = (result,) if isinstance(result, str) else result
            selection = workspace.WorkspaceImport(kind, tuple(Path(p) for p in paths))
            return service.action("import_files", task_id, version, selection)
        except Exception:
            return {"success": False, "error": "导入未完成，请刷新作业后重新选择。"}

    def homework_preview(self, task_id, version, group, index, page=1):
        service = self._homework
        if not service:
            return {"success": False, "error": "请先登录。"}
        try:
            task = workspace.current_task(service.workflow, task_id, version)
            data = workspace.preview(service.workflow.root, task, group, index, page)
            if service is not self._homework:
                return {"success": False, "error": "登录账号已变化，请重新选择。"}
            workspace.current_task(service.workflow, task_id, version)
            return data
        except Exception:
            return {"success": False, "error": "无法预览，文件可能已变化、格式不支持或超出预览限制。请定位原件。"}

    def set_deepseek_key(self, value):
        if not self._homework:
            return {"success": False, "error": "请先登录。"}
        return self._homework.set_deepseek_key(value)

    def set_gemini_key(self, value):
        if not self._homework:
            return {"success": False, "error": "请先登录。"}
        return self._homework.set_gemini_key(value)

    def _set_window(self, window: webview.Window):
        self._window = window

    def emit_event(self, event_data: dict):
        """向前端 JavaScript 发送事件消息"""
        if not self._window:
            return
        try:
            js_code = f"window.onDownloadEvent && window.onDownloadEvent({json.dumps(event_data, ensure_ascii=False)});"
            self._window.evaluate_js(js_code)
        except Exception:
            logger.debug("界面已关闭，未能发送进度。")

    def get_initial_state(self) -> dict:
        """获取应用初始化状态（保存路径、登录态、课程列表缓存）"""
        download_dir = str(DEFAULT_DOWNLOAD_DIR.resolve())
        is_logged_in = False
        user_name = ""
        courses_data = []

        # 尝试复用本地登录会话
        session = load_session_from_file()
        if session:
            valid, user_data = verify_session(session)
            if valid:
                self._connect(session, user_data)
                is_logged_in = True
                if isinstance(user_data, dict):
                    user_name = user_data.get("name") or user_data.get("username") or ""

                try:
                    self.cached_courses = self._client.get_enrolled_courses()
                    courses_data = [
                        {
                            "course_id": c.course_id,
                            "name": c.name,
                            "course_code": c.course_code,
                            "semester": c.semester,
                        }
                        for c in self.cached_courses
                    ]
                except Exception:
                    logger.warning("预拉取课程失败。")
            else:
                session.close()

        return {
            "download_dir": download_dir,
            "is_logged_in": is_logged_in,
            "user_name": user_name,
            "courses": courses_data,
        }

    def choose_directory(self) -> str | None:
        """弹出系统原生文件夹选择对话框"""
        if not self._window:
            return None

        result = self._window.create_file_dialog(
            webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG,
            directory=str(DEFAULT_DOWNLOAD_DIR.parent.resolve()),
        )
        if result and len(result) > 0:
            self._folders.add(Path(result[0]).resolve())
            return result[0]
        return None

    def login(self, remember=True) -> dict:
        """触发统一身份认证登录"""
        try:
            if self._in_use():
                return {"success": False, "error": "请等待当前操作完成再切换账号。"}
            session = get_authenticated_session(force_relogin=True, auth_file=AUTH_STATE_FILE if remember is True else None)
            user_info = TronClassClient(session).get_current_user()
            self._connect(session, user_info)
            name = ""
            if user_info:
                name = user_info.get("name") or user_info.get("username") or ""
            return {"success": True, "user_name": name}
        except Exception:
            return {"success": False, "error": "登录未完成，请检查浏览器和网络后重试。"}

    def get_courses(self) -> list[dict]:
        """从畅课拉取已选课程列表"""

        if not self._client:
            return []

        try:
            self.cached_courses = self._client.get_enrolled_courses()
            return [
                {
                    "course_id": c.course_id,
                    "name": c.name,
                    "course_code": c.course_code,
                    "semester": c.semester,
                }
                for c in self.cached_courses
            ]
        except Exception:
            logger.error("课程读取失败。")
            return []

    def preview_download(self, course_ids, directory, scope):
        """Only offer opaque, account-bound selections from the enrolled course list."""
        with self._download_lock:
            if not self._client or self._scanning or (self._download_thread and self._download_thread.is_alive()):
                return {"error": "请先登录或等待当前下载结束。"}
            if (not isinstance(course_ids, list) or any(type(cid) is not int or cid <= 0 for cid in course_ids)
                    or not isinstance(directory, str) or not directory):
                return {"error": "请选择有效课程和保存目录。"}
            try:
                target = Path(directory).resolve()
            except (OSError, RuntimeError, ValueError):
                return {"error": "请重新选择保存目录。"}
            if target not in self._folders or scope not in ("all", "homework", "courseware"):
                return {"error": "请重新选择保存目录和下载范围。"}
            courses = [c for c in self.cached_courses if c.course_id in course_ids]
            if not courses or len(courses) != len(set(course_ids)):
                return {"error": "课程列表已变化，请刷新后重试。"}
            self._scanning = True
            self._download_cancel.clear()
            self._preview.clear()
        try:
            items, errors, seen = [], [], set()
            loader = Downloader(target, self._session, account=self._account)
            for index, course in enumerate(courses, 1):
                self.emit_event(dict(type="scan", current=index, total=len(courses)))
                for category, fetch in (("courseware", self._client.get_courseware_files),
                                        ("homework", self._client.get_homework_files)):
                    if self._download_cancel.is_set():
                        self._preview.clear()
                        return {"cancelled": True}
                    if scope not in ("all", category):
                        continue
                    try:
                        files = fetch(course.course_id)
                    except Exception:
                        errors.append(course.name + (" · 课件" if category == "courseware" else " · 作业"))
                        continue
                    for item in files:
                        if self._download_cancel.is_set():
                            self._preview.clear()
                            return {"cancelled": True}
                        identity = (course.course_id, item.file_id, item.file_name, item.modified)
                        if identity in seen:
                            continue
                        seen.add(identity)
                        token = secrets.token_hex(12)
                        status = loader.status(course.name, item)
                        items.append(dict(item.public(), token=token, course=course.name,
                                          semester=course.semester, status=status))
                        if item.allowed and status != "restricted":
                            self._preview[token] = (course, item)
            if self._download_cancel.is_set():
                self._preview.clear()
                return {"cancelled": True}
            self._preview_directory = target
            return {"items": items, "errors": errors}
        except Exception:
            self._preview.clear()
            return {"error": "无法读取资料清单，请检查登录状态和保存目录。"}
        finally:
            self._scanning = False

    def start_download(self, tokens):
        with self._download_lock:
            if self._scanning or (self._download_thread and self._download_thread.is_alive()):
                return {"error": "请等待当前下载结束。"}
            if (not isinstance(tokens, list) or not tokens or
                    any(not isinstance(t, str) or t not in self._preview for t in tokens)):
                return {"error": "文件清单已失效，请重新选择。"}
            selected, courses = {}, {}
            for token in dict.fromkeys(tokens):
                course, item = self._preview[token]
                courses[course.course_id] = course
                selected.setdefault(course.course_id, []).append(
                    (item, "课件" if item.category == "courseware" else "作业"))
            self._preview.clear()
            self._download_cancel.clear()
            self._download_thread = threading.Thread(
                target=self._download_worker,
                args=(list(courses.values()), self._preview_directory, False, False, selected),
                daemon=True,
            )
            self._download_thread.start()
            return {"success": True}

    def cancel_download(self):
        """请求中止当前下载"""
        self._download_cancel.set()
        self.emit_event({"type": "log", "message": "[中断] 用户请求停止任务，正在退出...", "level": "retry"})

    def open_folder(self, folder_path_str: str):
        """调用系统默认文件管理器打开目录"""
        path = Path(folder_path_str).resolve()
        if not any(path.is_relative_to(root) for root in self._folders):
            return
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            return

        system = platform.system()
        try:
            if system == "Windows":
                os.startfile(str(path))
            elif system == "Darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception:
            logger.error("打开目录失败，请检查文件管理器与目录权限。")

    def _download_worker(
        self,
        courses: list[Course],
        download_dir: Path,
        include_courseware: bool,
        include_homework: bool,
        selected=None,
    ):
        """实际在子线程中运行的流水线"""
        cancel = self._download_cancel
        counts = {"downloaded": 0, "skipped": 0, "failed": 0}
        retry = []
        total = len(courses)

        def log(message, level="normal"):
            self.emit_event({"type": "log", "message": message, "level": level})

        def transfer(index, course, item, label, position, length, second=False):
            # A course has equal weight in the batch; only the inner bar tracks file bytes.
            start = last = None
            offset = 0

            def progress(done, size):
                nonlocal start, last, offset
                now = time.monotonic()
                if start is None or done < offset:
                    start, offset = now, done
                if last is not None and now - last < 0.2 and done != size:
                    return
                last = now
                elapsed = now - start
                rate = (done - offset) / elapsed if elapsed > 0 else 0
                ratio = min(done / size, 1) if size else 0
                overall = (index - 1 + (position + ratio) / length) / total
                speed = ""
                if rate > 0:
                    speed = f"{rate / 1048576:.1f} MiB/s" if rate >= 1048576 else f"{rate / 1024:.1f} KiB/s"
                self.emit_event(dict(type="progress", course_index=index, total_courses=total,
                                     course_name=course.name, current_file=f"[{label}] {item.file_name}",
                                     percent=99 if second else min(99, int(overall * 100)),
                                     bytes_done=done, bytes_total=size, file_percent=int(100 * ratio),
                                     speed=speed))

            kwargs = {"max_retries": 3} if second else {}
            ok, msg, _ = downloader.download_file(course.name, item, progress=progress, cancel=cancel, **kwargs)
            if ok:
                counts["downloaded"] += 1
                log(msg, "success")
            elif "[增量跳过]" in msg:
                counts["skipped"] += 1
            elif not cancel.is_set():
                log(msg, "error")
                if not second:
                    counts["failed"] += 1
                    retry.append((index, course, item, label, position, length))
            if second and (ok or "[增量跳过]" in msg):
                counts["failed"] -= 1

        try:
            if not courses:
                raise ValueError("未找到所选课程，请刷新课程列表。")
            downloader = Downloader(download_dir, self._session, account=self._account)
            for index, course in enumerate(courses, 1):
                if cancel.is_set():
                    break
                self.emit_event(dict(type="progress", course_index=index, total_courses=total,
                                     course_name=course.name, current_file="正在检索资源…",
                                     percent=int(100 * (index - 1) / total), file_percent=0, speed=""))
                log(f"[{index}/{total}] {course.name}")
                files = list((selected or {}).get(course.course_id, []))
                for enabled, label, fetch in (
                    (include_courseware, "课件", self._client.get_courseware_files),
                    (include_homework, "作业", self._client.get_homework_files),
                ):
                    if not enabled or cancel.is_set():
                        continue
                    try:
                        files.extend((item, label) for item in fetch(course.course_id))
                    except Exception:
                        counts["failed"] += 1
                        log(f"{course.name} · 扫描{label}失败，请检查登录状态和网络。", "error")
                for pos, (item, label) in enumerate(files):
                    if not item.allowed:
                        counts["skipped"] += 1
                        continue
                    if cancel.is_set():
                        break
                    transfer(index, course, item, label, pos, len(files))

            if retry and not cancel.is_set():
                log(f"正在重试 {len(retry)} 个未完成的文件", "retry")
                for args in retry:
                    if cancel.is_set():
                        break
                    transfer(*args, second=True)
        except Exception:
            counts["failed"] += 1
            log("无法继续下载，请检查保存目录和课程列表。", "error")
        finally:
            if not cancel.is_set() and not counts["failed"]:
                self.emit_event(dict(type="progress", course_index=total, total_courses=total,
                                     course_name="下载完成", current_file="", percent=100, file_percent=100, speed=""))
            self.emit_event(dict(type="finished", cancelled=cancel.is_set(), **counts))
