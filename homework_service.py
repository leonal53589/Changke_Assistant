"""Desktop background jobs. Automatic runs can sync and generate, never submit."""
import threading
from copy import deepcopy

import homework_ai
import homework_codex
import homework_deepseek
import homework_engines
import homework_evidence
import homework_gemini
import homework_models
import homework_preferences as preferences
import homework_workspace as workspace
from config import DEFAULT_DOWNLOAD_DIR
from homework_lms import HomeworkLMS
from homework_workflow import HomeworkWorkflow, message, validate_selection, validate_submission


_SYNC = {"sync", "prepare", "auto_on", "auto_generate_on"}
_SINGLE = {"generate", "generate_text", "revise"}
_LOCAL = workspace.ACTIONS | {"course_policy", "task_ai"}
_GENERATE = _SINGLE | {"prepare", "prepare_selected", "auto_generate_on"}
_ACTIONS = _SYNC | _GENERATE | _LOCAL | {
    "detect", "engine_codex", "engine_api", "engine_off", "auto_generate_off",
    "auto_off", "submit", "cancel", "codex_settings", "test_engine",
    "engine_deepseek", "engine_gemini", "deepseek_settings", "gemini_settings", "reconcile", "restore",
}


class HomeworkService:
    def __init__(self, session, account, *, live=False, directory=DEFAULT_DOWNLOAD_DIR):
        # A new sign-in or a parallel legacy download must not change this job's session.
        lms = HomeworkLMS(deepcopy(session))
        self.workflow = HomeworkWorkflow(lms, account, directory, live=live, progress=self._progress,
                                         cancel=threading.Event(), queue=self._queue)
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._worker = None
        self._busy = self._can_cancel = False
        self._status = self._error = ""
        self._current = ("", 0, 0)
        self._codex = self._detect()
        self._gemini = self._detect_gemini()
        self._test_result = ""
        self._file_cache = {}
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
        try:
            api_model = homework_ai.ai_model()
        except ValueError:
            api_model = ""
        codex_ready, codex_status, models, note = self._codex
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
        legacy_api = bool(api_model) and "engine" not in data
        engine = data.get("engine", "api" if legacy_api else "codex")
        if engine not in (*homework_engines.ENGINES, "off"):
            engine = "off"
        model = ""
        if engine == "codex" and valid:
            model = homework_codex.label(chosen, effort)
        elif engine == "api":
            model = api_model
        extra = {}
        try:
            has_key = bool(homework_deepseek.key(self.workflow.deepseek_key))
            key_note = "密钥已配置" if has_key else "请填写 API Key"
        except ValueError as exc:
            has_key, key_note = False, str(exc)
        for provider, (ready, status) in (("deepseek", (has_key, key_note)), ("gemini", self._gemini)):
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
        return dict(engine=engine, ai_ready=bool(model), model=model, api_model=api_model,
                    api_ready=bool(api_model), codex_ready=codex_ready, codex_status=codex_status,
                    codex_model=chosen, codex_effort=effort,
                    codex_models=deepcopy(models), codex_models_note=note,
                    auto_generate=engine != "off" and data.get("auto_generate") is True,
                    course_policies=data.get("course_policies", {}),
                    test_result=self._test_result, **extra)

    def state(self):
        with self._lock:
            data = self.workflow.read()
            settings = self._settings(data)
            tasks = sorted(data["tasks"].values(), key=lambda t: t["due_at"] or "9999")
            for task in tasks:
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
            return dict(tasks=tasks, updates=data.get("updates", []), busy=self._busy,
                        error=self._error, root=str(self.workflow.root),
                        last_sync=data["last_sync"], auto=data["auto"], live=self.workflow.live,
                        can_cancel=self._can_cancel and not stopping, running_id=task_id,
                        queue_index=index, queue_total=total, **settings,
                        progress="正在停止生成…" if stopping else self._status)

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
            if self._busy:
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
                    if provider == "codex":
                        task_id, version = homework_models.validate(task_id, version, settings["codex_models"])
                    else:
                        task_id, version = homework_engines.validate(provider, task_id, version)
                except ValueError as exc:
                    return {"success": False, "error": message(exc)}
            if action in _SINGLE or action == "prepare_selected":
                for key in (task_id if action == "prepare_selected" else [task_id]):
                    profile = preferences.effective(data["tasks"].get(key, {}), settings)
                    if not profile["ready"]:
                        return {"success": False, "error": profile["error"]}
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
                has_engine = settings["ai_ready"] or any(t.get("ai_override") for t in data["tasks"].values())
                enabled = settings["auto_generate"] or "auto" in settings["course_policies"].values()
                prepare = bool(has_engine and enabled)
            policy_sync = prepare and action in _SYNC - {"prepare"}
            self._can_cancel = prepare or (
                action == "test_engine" and engine in ("gemini", "codex"))
            self.workflow.cancel.clear()
            self._busy = True
            self._status = "正在检测本机 AI 引擎" if action == "detect" else "正在处理作业"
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
            if action == "detect":
                detected = self._detect()
                gemini = self._detect_gemini()
                with self._lock:
                    self._codex, self._gemini = detected, gemini
            elif action == "test_engine":
                key = {"deepseek":self.workflow.deepseek_key, "gemini":self.workflow.gemini_key}.get(engine)
                result = homework_engines.test_engine(engine, task_id, version, cancel=self.workflow.cancel,
                                                       progress=self._progress, api_key=key)
                with self._lock:
                    self._test_result = result
            elif action.endswith("_settings"):
                self.workflow.run(action, task_id, version)
            elif action in _SINGLE | _LOCAL | {"submit", "reconcile", "restore", "prepare_selected"}:
                self.workflow.run(action, task_id, version, feedback, engine=engine)
            else:
                if action not in ("prepare", "sync"):
                    self.workflow.run(action, engine=engine)
                if action in _SYNC and not self._closed.is_set():
                    self.workflow.run("auto_sync" if policy_sync else "sync", prepare=prepare, engine=engine)
        except Exception as exc:
            with self._lock:
                self._error = message(exc)
        finally:
            with self._lock:
                self._busy = self._can_cancel = False
                self._status = ""
                self._current = ("", 0, 0)
                self._worker = None
