"""Desktop background jobs. Automatic runs can sync and generate, never submit."""
import threading
import sys
import secrets
from contextlib import contextmanager
from copy import deepcopy
from filelock import Timeout

import homework_ai
import homework_annotations as annotations
import homework_antigravity
import homework_codex
import homework_deepseek
import homework_engines
import homework_evidence
import homework_gemini
import homework_jobs
import homework_models
import homework_lab
import homework_environment
import homework_preferences as preferences
import homework_skill_library as library
import homework_skill_sources as sources
import homework_usage
import homework_workspace as workspace
from config import DEFAULT_DOWNLOAD_DIR
from homework_lms import HomeworkLMS
from homework_workflow import HomeworkWorkflow, message, validate_selection, validate_submission


_SYNC = {"sync", "prepare", "auto_on", "auto_generate_on"}
_SINGLE = {"generate", "generate_text", "revise", "resume", "reuse", "enqueue"}
_LOCAL = workspace.ACTIONS | {"course_policy", "task_ai"}
_GENERATE = _SINGLE | {"prepare", "prepare_selected", "auto_generate_on"}
_LAB = {"lab_check", "lab_prepare"}
_ACTIONS = _LAB | _SYNC | _GENERATE | _LOCAL | preferences.CONFIG | {
    "usage_price",
    "api_settings", "dequeue",
    "detect", "engine_codex", "engine_api", "engine_off", "auto_generate_off",
    "auto_off", "submit", "cancel", "codex_settings", "test_engine",
    "engine_deepseek", "engine_gemini", "deepseek_settings", "gemini_settings", "reconcile", "restore",
    "engine_antigravity", "antigravity_settings",
}


class HomeworkService:
    def __init__(self, session, account, *, live=False, directory=DEFAULT_DOWNLOAD_DIR):
        # A new sign-in or a parallel legacy download must not change this job's session.
        lms = HomeworkLMS(deepcopy(session))
        self.workflow = HomeworkWorkflow(lms, account, directory, live=live, progress=self._progress,
                                         cancel=threading.Event(), queue=self._queue)
        self.workflow.jobs.recover()
        self._manual_group = "desktop-" + self.workflow.group
        self._accept_queue = False
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._worker = None
        self._busy = self._can_cancel = self._testing = False
        self._status = self._error = ""
        self._current = ("", 0, 0)
        self._codex = self._detect()
        self._gemini = self._detect_gemini()
        self._antigravity = homework_antigravity.detect()
        self._test_result = ""
        self._file_cache = {}
        self._proposals = {}
        self._skill_previews = {}
        self._lab_report = None
        self._lab_busy = False
        self.workflow.desktop_settings = self._settings

    def _detect_gemini(self):
        try:
            return homework_gemini.detect(api_key=self.workflow.gemini_key)
        except Exception:
            return False, "无法检测 Gemini CLI，请检查安装和登录状态。"

    def set_deepseek_key(self, value):
        return self._set_key("deepseek", value)

    def set_gemini_key(self, value):
        return self._set_key("gemini", value)

    def _set_key(self, provider, value):
        with self._lock:
            if self._closed.is_set() or self._busy:
                return {"success": False, "error": "请在工作台空闲时更换密钥。"}
            if not isinstance(value, str):
                return {"success": False, "error": "请填写有效密钥。"}
            try:
                if provider == "deepseek":
                    self.workflow.deepseek_key = homework_deepseek.key(value)
                else:
                    self.workflow.gemini_key = homework_gemini.key(value)
                    self._gemini = self._detect_gemini()
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            self._test_result = ""
            self._error = ""
            return {"success": True}

    @staticmethod
    def _detect():
        try:
            ready, status = homework_codex.detect()
        except Exception:
            # Never expose the CLI's raw login output to the webview.
            return False, "无法检测 Codex CLI，请检查安装和登录状态。", [], ""
        if not ready:
            return False, status, [], ""
        try:
            models, note = homework_models.catalog()
        except Exception:
            models, note = [], "暂时无法获取模型列表，仍可使用 CLI 默认设置。"
        return True, status, models, note

    def _progress(self, text):
        with self._lock:
            self._status = text

    def _queue(self, task_id, index, total):
        with self._lock:
            self._current = task_id, index, total

    def start(self):
        threading.Thread(target=self._periodic, daemon=True).start()

    def close(self):
        with self._lock:
            self._closed.set()
            self._proposals.clear()
            self._skill_previews.clear()
            self.workflow.deepseek_key = ""
            self.workflow.gemini_key = ""
            if self._can_cancel:
                self.workflow.cancel.set()
            worker = self._worker
        # Give a running Codex process time to stop before the desktop exits.
        if worker and worker is not threading.current_thread():
            worker.join(timeout=3)

    def _periodic(self):
        while not self._closed.is_set():
            try:
                if self.workflow.read()["auto"]:
                    self.action("sync")
            except Exception as exc:
                with self._lock:
                    self._error = message(exc)
            self._closed.wait(15 * 60)

    def _settings(self, data):
        return _provider_settings(data, self._codex, self._gemini, self.workflow.deepseek_key, self._test_result,
                                  antigravity=self._antigravity)

    def state(self):
        with self._lock:
            data = self.workflow.read()
            settings = self._settings(data)
            settings["lab"].update(diagnostics=self._lab_report, checking=self._lab_busy, linux=sys.platform == "linux")
            tasks = sorted(data["tasks"].values(), key=lambda t: t["due_at"] or "9999")
            for task in tasks:
                task.pop("pdf_sources", None)
                task.setdefault("course_id", int(task["id"].split("-")[0]))
                task.setdefault("last_error", "")
                task.setdefault("ai_override", None)
                task["course_policy"] = preferences.policy(data, task)
                task["effective_ai"] = preferences.effective(task, settings)
                task["files_changed"] = workspace.files_changed(self.workflow.root, task, self._file_cache)
                task["analysis"] = homework_evidence.analyze(task)
                task.pop("requirements_text", None)
                task.setdefault("has_images", homework_engines.has_images(task["materials"], task["description"]))
                task.setdefault("platform_status", "submitted" if task["status"] == "submitted" else "unknown")
                task["history"] = [{k: row.get(k) for k in ("version", "updated_at", "model", "files", "status")}
                                   for row in task.get("history", [])]
                if task["status"] == "submitting" and not self._busy:
                    task.update(status="uncertain", message="上次提交未能确认，请在畅课核对。")
            task_id, index, total = self._current
            stopping = self._can_cancel and self.workflow.cancel.is_set()
            jobs = self.workflow.jobs.public(data["tasks"])
            for job in jobs:
                if data["tasks"][job["id"]]["files_changed"]:
                    job["can_reuse"] = False
            return dict(accept_queue=not self._busy or (self._accept_queue and not stopping),
                        usage=homework_usage.summary(self.workflow.root),
                        tasks=tasks, jobs=jobs, updates=data.get("updates", []), busy=self._busy,
                        error=self._error, root=str(self.workflow.root),
                        last_sync=data["last_sync"], auto=data["auto"], live=self.workflow.live,
                        can_cancel=self._can_cancel and not stopping, testing=self._testing, running_id=task_id,
                        queue_index=index, queue_total=total, **settings,
                        progress="正在停止生成…" if stopping else self._status)

    def _skill_ready(self):
        if self._closed.is_set():
            raise library.Stale()
        if self._busy:
            raise ValueError("请在工作台空闲时修改提示词。")

    def skills(self):
        # Keep prompts out of the background status poll and all public task records.
        with self._lock:
            self._skill_ready()
            return library.read(self.workflow.root)

    def skill_preview(self, revision, kind, value, choose):
        if self.skills()["revision"] != revision:
            raise library.Stale()
        # Network and native dialogs must not hold the account or generation lock.
        if kind == "github":
            item = sources.github(value)
        elif kind in ("file", "folder") and value == "":
            path = choose(kind == "folder")
            if path is None:
                return dict(success=False, cancelled=True)
            item = sources.local(path, folder=kind == "folder")
        else:
            raise ValueError("请选择支持的导入方式。")
        with self._lock:
            self._skill_ready()
            library.read(self.workflow.root, revision)
            token = secrets.token_hex(24)
            if len(self._skill_previews) >= 8:
                self._skill_previews.pop(next(iter(self._skill_previews)))
            self._skill_previews[token] = (revision, item["source"])
            return dict(success=True, token=token, **item)

    def skill_change(self, revision, action, payload):
        if not isinstance(payload, dict) or not isinstance(revision, str):
            raise ValueError("提示词设置无效。")
        with self._lock:
            self._skill_ready()
            source = "手写"
            if action == "add":
                payload = dict(payload)
                token = payload.pop("token", "")
                if token != "":
                    preview = self._skill_previews.get(token) if isinstance(token, str) else None
                    if not preview or preview[0] != revision:
                        raise library.Stale()
                    source = preview[1]
            homework_jobs.regular(self.workflow.root / ".workflow.lock")
            try:
                with self.workflow.lock:
                    result = library.change(self.workflow.root, revision, action, payload, source=source)
            except Timeout:
                raise ValueError("其他窗口正在处理待办，请稍后再试。") from None
            self._skill_previews.clear()
            return result

    def annotation_document(self, task_id, version, index, member):
        state = self.workflow.read()
        task = annotations.current(state, task_id, version)
        delivery = annotations.Delivery(self.workflow.root, task)
        report = delivery.select(index, member)
        profile = preferences.effective(task, self._settings(state))
        workspace.current_task(self.workflow, task_id, version)
        return dict(success=True, documents=delivery.items, name=report.name, text=report.text,
                    index=report.index, member=report.member, digest=report.signature(task, profile),
                    model=profile["label"], ready=profile["ready"], error=profile["error"])

    @contextmanager
    def _annotation(self, task_id, version, *, generating):
        # pywebview already dispatches RPCs on worker threads. Keep the result
        # with this caller, not in the shared status poll or the generation queue.
        with self._lock:
            if self._closed.is_set() or self._busy:
                raise ValueError("请在工作台空闲时处理批注。")
            self._busy = True
            self._can_cancel = generating
            self.workflow.cancel.clear()
            self._worker = threading.current_thread()
            self._status = "正在按批注修改报告" if generating else "正在另存报告"
            self._current = task_id, 1, 1
        try:
            homework_jobs.regular(self.workflow.root / ".workflow.lock")
            with self.workflow.lock:
                self.workflow.state = self.workflow.read()
                task = annotations.current(self.workflow.state, task_id, version)
                yield task
        except Timeout:
            raise ValueError("其他窗口正在处理待办，请稍后再试。") from None
        except homework_codex.Cancelled:
            raise ValueError("已停止批注修改，原报告未改变。") from None
        finally:
            with self._lock:
                self._busy = self._can_cancel = False
                self._current = ("", 0, 0)
                self._status = ""
                self._worker = None

    def suggest(self, task_id, version, payload):
        with self._annotation(task_id, version, generating=True) as task:
            profile = preferences.effective(task, self._settings(self.workflow.state))
            result = annotations.suggest(self.workflow, task, payload, profile)
            token = secrets.token_hex(24)
            with self._lock:
                self.workflow._check_cancel()
                if len(self._proposals) >= 8:
                    del self._proposals[next(iter(self._proposals))]
                self._proposals[token] = result
            return dict(success=True, token=token, edits=result.public())

    def accept_annotations(self, task_id, version, token, ids):
        with self._annotation(task_id, version, generating=False) as task:
            proposal = self._proposals.get(token) if isinstance(token, str) else None
            if proposal is None:
                return dict(success=False, expired=True, error="本次建议已失效，请重新发送批注。")
            new_version = annotations.accept(self.workflow, task, proposal, ids)
            with self._lock:
                self._proposals = {k: p for k, p in self._proposals.items() if p.task_id != task_id}
            return dict(success=True, version=new_version)

    def action(self, action, task_id="", version="", feedback=""):
        if not isinstance(action, str) or action not in _ACTIONS:
            return {"success": False, "error": "操作无效。"}
        with self._lock:
            if self._closed.is_set():
                return {"success": False, "error": "工作台已关闭。"}
            if action == "cancel":
                if not self._can_cancel:
                    return {"success": False, "error": "当前没有可停止的生成任务。"}
                self.workflow.cancel.set()
                return {"success": True}
            if self._busy and (action not in ("enqueue", "dequeue") or not self._accept_queue
                               or self.workflow.cancel.is_set()):
                return {"success": False, "error": "正在处理作业，请稍后再试。"}
            data = self.workflow.read()
            if action == "prepare_selected":
                try:
                    validate_selection(task_id, data["tasks"])
                except ValueError as exc:
                    return {"success": False, "error": str(exc)}
                task_id = dict(task_id)
            elif (not isinstance(task_id, str) or not isinstance(version, str)
                  or not isinstance(feedback, workspace.WorkspaceImport if action == "import_files" else str)):
                return {"success": False, "error": "无效的任务参数。"}
            if action in _LAB:
                try:
                    values = preferences.configure("lab_config", feedback)
                    if action == "lab_prepare" and values["lab_image"] not in ("", "local-python", homework_environment.DEFAULT_IMAGE):
                        raise ValueError("一键准备仅支持内置实验环境。")
                except (ValueError, TypeError):
                    return {"success": False, "error": "实验环境参数无效，请检查名称和修复次数。"}
            if action == "usage_price":
                try:
                    params = preferences.parse_options(feedback, 1024)
                    if set(params) != {"engine", "model", "input_price", "output_price"}:
                        raise ValueError("请同时提供模型与输入、输出单价。")
                    homework_usage.set_price(self.workflow.root, **params)
                except ValueError as exc:
                    return {"success": False, "error": str(exc)}
                self._error = ""
                return {"success": True}
            if action in preferences.CONFIG or action in ("enqueue", "dequeue", "resume", "reuse"):
                try:
                    if action in preferences.CONFIG:
                        preferences.configure(action, feedback)
                    else:
                        task = data["tasks"].get(task_id)
                        if not task or not version or version != task["version"]:
                            raise ValueError("作业版本已变化，请刷新后再试。")
                        if action == "dequeue":
                            if self._current[0] == task_id:
                                raise ValueError("当前作业正在处理，请使用停止生成。")
                            self.workflow.jobs.dequeue(task_id, version)
                            return {"success": True}
                        if action == "enqueue":
                            validate_selection({task_id: version}, data["tasks"])
                            if self._current[0] == task_id:
                                raise ValueError("此作业已经在处理。")
                            profile = self.workflow._profile(task, data.get("engine"), data)
                            self.workflow.jobs.enqueue(task, profile, group=self._manual_group)
                            if self._busy:
                                return {"success": True}
                        else:
                            self.workflow.jobs.open(task, reuse=action == "reuse")
                except (ValueError, RuntimeError, OSError) as exc:
                    return {"success": False, "error": message(exc)}
            if action == "submit":
                try:
                    validate_submission(self.workflow.live, data["tasks"].get(task_id), version)
                except (PermissionError, ValueError) as exc:
                    return {"success": False, "error": message(exc)}
            if action == "generate_text" and not feedback.strip():
                return {"success": False, "error": "请填写已核对的图片转录内容。"}
            settings = self._settings(data)
            engine = settings["engine"]
            if action in _LOCAL or action == "revise":
                task = data["tasks"].get(task_id)
                if not task or not version or task["version"] != version:
                    return {"success": False, "error": "作业版本已变化，请刷新后再试。"}
                try:
                    if action == "task_ai":
                        preferences.choice(preferences.parse_options(feedback, 1024), settings["codex_models"])
                    elif action == "revise":
                        preferences.revision(feedback, len(task["files"]))
                    elif action == "course_policy" and feedback == "auto" and engine == "off":
                        raise ValueError("请先选择生成引擎。")
                except ValueError as exc:
                    return {"success": False, "error": str(exc)}
            if action.endswith("_settings"):
                # For this RPC the two string arguments are the model and reasoning effort.
                try:
                    provider = action.removesuffix("_settings")
                    if provider == "api":
                        task_id, version = preferences.api_choice(task_id, version)
                    elif provider == "codex":
                        task_id, version = homework_models.validate(task_id, version, settings["codex_models"])
                    else:
                        task_id, version = homework_engines.validate(provider, task_id, version)
                except ValueError as exc:
                    return {"success": False, "error": message(exc)}
            if action in ("resume", "reuse", "enqueue"):
                pass  # Readiness is checked against the pinned provider under the writer lock.
            elif action in _SINGLE or action == "prepare_selected":
                for key in (task_id if action == "prepare_selected" else [task_id]):
                    profile = preferences.effective(data["tasks"].get(key, {}), settings)
                    if not profile["ready"]:
                        return {"success": False, "error": profile["error"]}
            elif action in _GENERATE and settings["smart_routing"] and engine != "off":
                if not settings["route_ready"]:
                    return {"success": False, "error": "允许使用的引擎均未就绪，请检查智能路由设置。"}
            elif action in _GENERATE | {"test_engine"} and not settings["ai_ready"]:
                reason = {"off": "请先选择生成引擎。", "api": "请先检查 API 地址和模型配置。",
                          "codex": settings["codex_models_note"] if settings["codex_ready"] else settings["codex_status"]}
                if engine in homework_engines.NAMES:
                    suffix = "_models_note" if settings[engine + "_ready"] else "_status"
                    reason[engine] = settings[engine + suffix]
                return {"success": False, "error": reason.get(engine) or "请检查设置。"}
            if action.startswith("engine_") or action.endswith("_settings") or action in ("detect", "test_engine"):
                self._test_result = ""
            # Recheck the persisted course rules under the writer lock, even if there
            # were no explicit course settings when the user requested this sync.
            prepare = action in _GENERATE
            if action in {"sync", "auto_on"} and engine != "off":
                has_engine = (settings["route_ready"] if settings["smart_routing"] else settings["ai_ready"])
                has_engine = has_engine or any(t.get("ai_override") for t in data["tasks"].values())
                enabled = settings["auto_generate"] or "auto" in settings["course_policies"].values()
                prepare = bool(has_engine and enabled)
            policy_sync = prepare and action in _SYNC - {"prepare"}
            self._accept_queue = prepare
            self._can_cancel = prepare or action in _LAB or (
                action == "test_engine" and engine in ("gemini", "codex", "antigravity"))
            self.workflow.cancel.clear()
            self._busy = True
            self._testing = action == "test_engine"
            self._lab_busy = action in _LAB
            if action in _LAB or action == "lab_config":
                self._lab_report = None
            self._status = "正在检测本机 AI 引擎" if action == "detect" else "正在处理作业"
            if action in _LAB:
                self._status = "正在准备并验证实验环境" if action == "lab_prepare" else "正在检查环境与依赖"
            if action == "test_engine":
                self._status = "正在用示例数据生成并核对 Word 报告"
                task_id, version = settings.get(engine + "_model", ""), settings.get(engine + "_effort", "")
            self._error = ""
            if action in _SINGLE:
                self._current = task_id, 1, 1
            args = action, task_id, version, feedback, engine, prepare, policy_sync
            self._worker = threading.Thread(target=self._work, args=args, daemon=True)
            self._worker.start()
        return {"success": True}

    def _work(self, action, task_id, version, feedback, engine, prepare, policy_sync=False):
        try:
            if action in _LAB:
                import json
                values = preferences.configure("lab_config", feedback)
                inspect = homework_environment.prepare if action == "lab_prepare" else homework_environment.diagnose
                report = inspect(values["lab_image"], cancel=self.workflow.cancel)
                self.workflow._check_cancel()
                if action == "lab_prepare" and report["ready"]:
                    self.workflow.run("lab_config", feedback=json.dumps(
                        dict(image=report["image"], repairs=values["repairs"])))
                with self._lock:
                    self._lab_report = report
            elif action == "detect":
                detected = self._detect()
                gemini = self._detect_gemini()
                antigravity = homework_antigravity.detect()
                with self._lock:
                    self._codex, self._gemini = detected, gemini
                    self._antigravity = antigravity
            elif action == "test_engine":
                key = {"deepseek":self.workflow.deepseek_key, "gemini":self.workflow.gemini_key}.get(engine)
                with homework_usage.track(self.workflow.root, "probe"):
                    result = homework_engines.test_engine(engine, task_id, version, cancel=self.workflow.cancel,
                                                          progress=self._progress, api_key=key)
                with self._lock:
                    self._test_result = result
            elif action.endswith("_settings"):
                self.workflow.run(action, task_id, version)
            elif action == "enqueue":
                pass  # The queue worker below claims the persisted item.
            elif action in _SINGLE | _LOCAL | preferences.CONFIG | {"submit", "reconcile", "restore", "prepare_selected"}:
                self.workflow.run(action, task_id, version, feedback, engine=engine)
            else:
                if action not in ("prepare", "sync"):
                    self.workflow.run(action, engine=engine)
                if action in _SYNC and not self._closed.is_set():
                    self.workflow.run("auto_sync" if policy_sync else "sync", prepare=prepare, engine=engine)
            if prepare:
                self._drain()
        except Exception as exc:
            with self._lock:
                self._error = message(exc)
        finally:
            with self._lock:
                if self._accept_queue:
                    try:
                        self.workflow.jobs.pause(self._manual_group)
                    except Exception as exc:
                        self._error = message(exc)
                self._busy = self._can_cancel = self._accept_queue = self._testing = self._lab_busy = False
                self._status = ""
                self._current = ("", 0, 0)
                self._worker = None

    def _drain(self):
        """Only consume requests explicitly queued for this session, in insertion order."""
        index = 0
        while True:
            with self._lock:
                if self.workflow.cancel.is_set() or self._closed.is_set():
                    return
                waiting = [r for r in self.workflow.jobs.read().values()
                           if r["group"] == self._manual_group and r["status"] == "queued"]
                if not waiting:
                    self._accept_queue = False
                    return
                index += 1
                row = waiting[0]
                self._current = row["id"], index, index + len(waiting) - 1
            self.workflow.run("queued", row["id"], row["version"], engine="off")


def _provider_settings(data, codex, gemini, deepseek_key=None, test_result="", *, antigravity=(False, "未选用")):
    """Resolve local choices without invoking any inference service."""
    try:
        env_model, _ = preferences.api_choice(homework_ai.ai_model())
        api_available = bool(env_model or homework_ai._endpoint())
        custom, level = preferences.api_choice(data.get("api_model", ""), data.get("api_effort", ""))
    except ValueError:
        api_available, env_model, custom, level = False, "", "", ""
    api_model = custom or env_model
    api_ready = bool(api_model and api_available)
    lab = homework_lab.lab_capabilities(image=data.get("lab_image"))
    lab.update(note=lab["error"] or ("使用断网的 Linux Python 标准库。" if lab["image"] == "local-python" else "请先检测镜像与工具链。"),
               repairs=data.get("repairs", 0))
    codex_ready, codex_status, models, note = codex
    chosen = effort = ""
    valid = False
    try:
        chosen, effort = homework_models.settings(data)
        if codex_ready:
            homework_models.validate(chosen, effort, models)
            valid = True
    except ValueError as exc:
        # Keep the login (and settings controls) available, but never silently
        # switch a stored choice to a different model after a catalog change.
        note = f"{exc} 请重新选择模型和推理强度。 {note}".strip()
    # An environment variable selects a provider, never consent for a new account.
    legacy_api = api_ready and "engine" not in data
    engine = data.get("engine", "api" if legacy_api else "codex")
    if engine not in (*homework_engines.ENGINES, "off"):
        engine = "off"
    model = ""
    if engine == "codex" and valid:
        model = homework_codex.label(chosen, effort)
    elif engine == "api" and api_ready:
        model = " · ".join(filter(None, (api_model, level)))
    api_effort = level
    extra = {}
    try:
        has_key = bool(homework_deepseek.key(deepseek_key))
        key_note = "密钥已配置" if has_key else "请填写 API Key"
    except ValueError as exc:
        has_key, key_note = False, str(exc)
    for provider, (ready, status) in (("deepseek", (has_key, key_note)), ("gemini", gemini),
                                      ("antigravity", antigravity)):
        choices, info = homework_engines.catalog(provider)
        try:
            m, level = homework_engines.settings(provider, data)
            if engine == provider and ready:
                model = homework_engines.label(provider, m, level)
        except ValueError as exc:
            m, level = data.get(provider + "_model", ""), data.get(provider + "_effort", "")
            info = f"{exc} 请重新选择模型和推理强度。"
        extra.update({provider + "_" + k: v for k, v in dict(
            ready=ready, status=status, model=m, effort=level,
            models=deepcopy(choices), models_note=info).items()})
    settings = dict(engine=engine, ai_ready=bool(model), model=model, api_model=api_model,
                api_ready=api_ready, api_available=api_available, api_custom_model=custom,
                api_effort=api_effort, api_env_model=env_model, lab=lab,
                vision=preferences.visual_settings(data), smart_routing=data.get("smart_routing", False),
                route_engines=data.get("route_engines", []), codex_ready=codex_ready, codex_status=codex_status, codex_valid=valid,
                codex_model=chosen, codex_effort=effort,
                codex_models=deepcopy(models), codex_models_note=note,
                auto_generate=engine != "off" and data.get("auto_generate") is True,
                course_policies=data.get("course_policies", {}),
                test_result=test_result, **extra)
    settings["route_ready"] = bool(preferences.routes(settings))
    return settings


def cli_routing(data):
    """Detect only CLI tools selected by account routing or per-assignment overrides."""
    providers = set(data.get("route_engines", []))
    providers.update(t["ai_override"]["engine"] for t in data["tasks"].values() if t.get("ai_override"))
    codex = HomeworkService._detect() if "codex" in providers else (False, "未选用", [], "")
    gemini = homework_gemini.detect() if "gemini" in providers else (False, "未选用")
    antigravity = homework_antigravity.detect() if "antigravity" in providers else (False, "未选用")
    return lambda current: _provider_settings(current, codex, gemini, antigravity=antigravity)
