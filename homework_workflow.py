"""Per-account, restartable homework workflow shared by the CLI and desktop app."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests
from filelock import FileLock, Timeout

import homework_ai
import homework_jobs
import homework_usage
import homework_lab
import homework_vision
import homework_codex
import homework_models
import homework_engines
import homework_evidence
import homework_preferences as preferences
import homework_skill
import homework_skill_library
import homework_workspace as workspace
from downloader import ManifestManager
from homework_lms import CST, Assignment, HomeworkLMS, LiveSubmission, delivery_limit, fingerprint, number
from homework_materials import build_context, readable_courseware


def now() -> str:
    return datetime.now(CST).isoformat(timespec="seconds")


def message(exc: Exception) -> str:
    # requests errors may include signed URLs. Do not persist them or expose them to JS.
    if isinstance(exc, requests.RequestException):
        return "网络请求失败，请检查网络和登录状态。"
    if isinstance(exc, PermissionError) and (exc.errno is not None or exc.filename is not None):
        return "本地读写失败，请检查目录权限和剩余空间。"
    if isinstance(exc, (ValueError, RuntimeError, PermissionError)):
        text = str(exc)
        if re.search(r"https?://|(?:authorization|cookie|api[-_]?key|token|signature|x-session-id)\s*[:=]"
                     r"|\b(?:sk-[a-z0-9_-]{12,}|AIza[a-z0-9_-]{20,})"
                     r"|(?:/[h]ome/|/[u]sers/|[a-z]:[\\/][u]sers[\\/])", text, re.I):
            return "操作未完成，错误详情含敏感信息，已隐藏。请核对登录状态、模型设置和资料目录。"
        return text[:400]
    if isinstance(exc, OSError):
        return "本地读写失败，请检查目录权限和剩余空间。"
    return f"数据异常（{type(exc).__name__}），请重新同步。"


def _save(path: Path, data: dict):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", suffix=".tmp", delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            # Windows readers can briefly hold the current index without FILE_SHARE_DELETE.
            # Retry just the atomic rename, never the task that produced this snapshot.
            for delay in (0.01, 0.02, 0.04, 0.08, 0.16, None):
                try:
                    temp.replace(path)
                    break
                except PermissionError as exc:
                    if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                        raise
                    time.sleep(delay)
        finally:
            f.close()
            temp.unlink(missing_ok=True)


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _task(a: Assignment, folder: Path) -> dict:
    return dict(id=a.id, course_id=a.course_id, course=a.course, title=a.title, due_at=a.due_at, kind=a.kind,
                description=a.description, folder=str(folder), revision=a.revision, materials=[],
                content_revision=a.content_revision, history=[], last_error="", platform_status="unknown",
                has_images=homework_engines.has_images([f.name for f in a.attachments], a.description),
                files=[], checks=[], runs=[], personal=[], finalized=False,
                preview="", status="pending", message="", version=uuid.uuid4().hex,
                can_generate=not a.restriction(), updated_at=now())


def validate_selection(selection, tasks):
    if not isinstance(selection, dict) or not selection:
        raise ValueError("请选择至少一项待生成作业。")
    for key, version in selection.items():
        task = tasks.get(key)
        if task and task.get("personal"):
            raise ValueError("已附个人材料的作业请单独启动生成。")
        if (not task or task["status"] != "ready" or not task["can_generate"] or not version
                or version != task["version"]):
            raise ValueError("所选作业已变化或不可生成，请刷新后重新选择。")


def validate_submission(live, task, version):
    """Check before queueing, and repeat under the account's writer lock."""
    if live is not True:
        raise PermissionError("当前未启用提交功能，请前往畅课提交。")
    if not task or not version or task.get("version") != version:
        raise ValueError("作业版本已变化，请刷新后再提交。")
    if task.get("kind") != "homework" or task.get("status") != "generated" or not task.get("can_generate"):
        raise ValueError("只能提交本人当前已生成的作业。")
    if task.get("sync_error"):
        raise ValueError("最近同步未成功，请先同步最新要求。")


def _history(task, root):
    """Keep recoverable versions of the same assignment, never duplicate their histories."""
    versions = task.get("history", [])
    if not task["files"] or task["status"] != "generated":
        return versions
    entry = {k: task[k] for k in ("version", "updated_at", "model", "engine", "skill", "status", "runs", "finalized",
                                  "files", "hashes", "preview", "pdf_sources", "edited_report",
                                  "checks", "inputs", "content_revision")
             if k in task}
    if workspace.files_changed(root, task):
        try:
            # Preserve the actual edited version and never attach old experiment results to it.
            entry.update(workspace.snapshot_edits(root, task))
        except (ValueError, OSError):
            # Missing, unsafe or excessive files cannot form a recoverable version.
            return versions
    return [entry, *versions][:5]


def _input_hashes(task):
    return sorted((Path(name).name, digest) for name, digest in task.get("inputs", {}).items())


def _verified_files(folder, task):
    if any(_hash(p) != task["inputs"][n] for n, p in
           zip(task["materials"], _paths(folder, task["materials"]))):
        raise ValueError("作业资料已变化，请重新生成。")
    files = {p.name: p.read_bytes() for p in _paths(folder, task["files"])}
    if not files or {k: hashlib.sha256(v).hexdigest() for k, v in files.items()} != task["hashes"]:
        raise ValueError("作业文件已变化，请重新生成。")
    return files


def _returned(row):
    """Only explicit withdrawal/return markers invalidate a dated, non-draft receipt."""
    return (row.get("is_returned") is True or bool(row.get("returned_at"))
            or row.get("is_withdrawn") is True or row.get("is_rejected") is True
            or str(row.get("status", "")).lower() in ("returned", "withdrawn", "rejected", "revoked"))


def _paths(folder: Path, relative: list[str]) -> list[Path]:
    paths = []
    for name in relative:
        path = folder / name
        if not path.is_file() or path.resolve() != path or not path.is_relative_to(folder) or not path.stat().st_size:
            raise ValueError("文件缺失、被替换或为空，请重新生成。")
        paths.append(path)
    return paths


_EXT = r"\.?(?:pdf|docx?|zip|rar|7z|pptx?|xlsx?|txt|py|ipynb|cpp|java)\b"
_FORMAT = re.compile(
    r"(?P<rule>仅(?:支持|接受|限|收|允许|可提交)|只(?:收|接受|支持|允许|能提交)|"
    r"必须(?:提交|上传)|提交格式(?:为|[：:])|文件格式(?:为|[：:]))\s*"
    rf"(?P<types>{_EXT}(?:\s*(?:、|[/／+]|和|或|及|以及)\s*{_EXT})*)", re.I | re.ASCII)


def delivery_issues(requirements: str, files: list[Path]) -> list[str]:
    """Check explicit format requirements during generation, restoration and submission."""
    limit = delivery_limit(requirements)
    if limit:
        return [limit]
    issues = []
    if any(re.search(r"学号|姓名|待填写|your[_ -]?(?:name|id)", p.stem, re.I) for p in files):
        issues.append("文件名仍含身份占位符，请补充姓名、学号后重新生成。")
    provided = {p.suffix.lower().lstrip(".") for p in files}
    for rule in _FORMAT.finditer(requirements):
        formats = rule["types"].lower()
        allowed = {s.lstrip(".") for s in re.findall(_EXT, formats, re.ASCII)}
        require_all = re.search(r"和|及|[+]", formats)
        exclusive = not rule["rule"].startswith("必须")
        if (not allowed.intersection(provided) or (exclusive and provided - allowed)
                or (require_all and allowed - provided)):
            issues.append(f"要求提交 {formats.upper()}，当前文件格式不符。")
    if re.search(r"最终提交的是一个压缩包|打包(?:为|成)一个压缩包", requirements):
        if len(files) != 1 or files[0].suffix.lower() != ".zip":
            issues.append("请按要求合并为一个压缩包。")
    return list(dict.fromkeys(issues))


class HomeworkWorkflow:
    """Only an explicit student submit action can send the current generated files."""

    def __init__(self, lms: HomeworkLMS, account: int, download_dir: Path, *, live=False,
                 progress=None, cancel=None, queue=None, codex_override=None):
        self.lms = lms
        self.account = number(account)
        self.download_dir = download_dir.resolve()
        self.root = self.download_dir / "待办作业" / str(self.account)
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.root.resolve() != self.root:
            raise ValueError("待办目录不能是符号链接。")
        self.index = self.root / ".tasks.json"
        self.lock = FileLock(str(self.root / ".workflow.lock"), timeout=0)
        self.progress = progress or (lambda text: None)
        self.cancel = cancel or threading.Event()
        self.queue = queue or (lambda task_id, index, total: None)
        self.live = live is True
        self.codex_override = codex_override
        self.engine_override = self.api_override = None
        self.jobs = homework_jobs.Store(self.root)
        self.group = uuid.uuid4().hex
        self.desktop_settings = None  # Supplied by the desktop service for live model availability.
        self.use_task_ai = True
        self.deepseek_key = None  # Never serialize or put in a child process environment.
        self.gemini_key = None
        self._course_snapshots = {}
        self.state = self.read()

    def read(self):
        if not homework_jobs.regular(self.index):
            return {"tasks": {}, "last_sync": "", "auto": True, "auto_generate": False, "updates": []}
        data = json.loads(self.index.read_text(encoding="utf-8"))
        if not isinstance(data.get("tasks"), dict):
            raise ValueError("本地待办记录损坏，已停止处理。")
        # Normalize in memory. The next locked write persists this migration without
        # modifying files, version IDs, submission receipts or interrupted jobs.
        for task in data["tasks"].values():
            task.setdefault("personal", [])
            task.setdefault("runs", [])
            task.setdefault("finalized", False)
            for item in (task, *task.get("history", [])):
                item.pop("approved_at", None)
                if item.get("status") in ("review", "simulated"):
                    item["status"] = "generated"
                    if "message" in item:
                        item["message"] = "作业文件已生成，可查看或继续修改。"
                for key in ("message", "last_error"):
                    if item.get(key):
                        item[key] = item[key].replace("并验收", "").replace("验收", "核对").replace("检查意见", "生成提示")
                if item.get("checks"):
                    item["checks"] = [note.replace("验收", "自检") for note in item["checks"]]
        return data

    def _store(self, task, status, detail):
        task.update(status=status, message=detail, updated_at=now())
        self.state["tasks"][task["id"]] = task
        _save(self.index, self.state)

    def _check_cancel(self):
        if self.cancel.is_set():
            raise homework_codex.Cancelled()

    def _recover_generation(self):
        # The per-account writer lock proves that the previous owner is gone.
        # Never restart an interrupted billable call on the next timer tick.
        marker = self.state.pop("generating", None)
        if not marker:
            return
        task = self.state["tasks"].get(marker["id"])
        if task and task["version"] == marker["version"] and task["status"] == "ready":
            task.update(model=marker["model"], status="blocked", updated_at=now(),
                        message="上次生成意外中断，未取得完整结果。请检查本地文件后手动重试。")
        _save(self.index, self.state)

    def run(self, action: str, task_id="", version="", feedback="", *, prepare=True, engine="api"):
        homework_jobs.regular(self.root / ".workflow.lock")
        try:
            with self.lock:
                self.state = self.read()
                self._recover_generation()
                if action in ("resume", "reuse"):
                    self.jobs.pause(interrupted=True, key=task_id)
                if action in ("task_ai", "course_policy", "import_files", "remove_personal", "select_final"):
                    self._local(action, task_id, version, feedback)
                elif action in preferences.CONFIG:
                    self.state.update(preferences.configure(action, feedback))
                elif action == "api_settings":
                    model, effort = preferences.api_choice(task_id, version)
                    self.state.update(api_model=model, api_effort=effort)
                elif action == "codex_settings":
                    model, effort = homework_models.validate(task_id, version)
                    self.state.update(codex_model=model, codex_effort=effort)
                elif action.endswith("_settings") and action.removesuffix("_settings") in homework_engines.NAMES:
                    provider = action.removesuffix("_settings")
                    model, effort = homework_engines.validate(provider, task_id, version)
                    self.state.update({provider + "_model": model, provider + "_effort": effort})
                elif action.startswith("engine_") and action.removeprefix("engine_") in (*homework_engines.ENGINES, "off"):
                    self.state.update(engine=action.removeprefix("engine_"))
                    preferences.pause_automatic(self.state)
                elif action in ("auto_generate_on", "auto_generate_off"):
                    self.state.update(engine=engine, auto_generate=action == "auto_generate_on")
                    if action == "auto_generate_off":
                        preferences.pause_automatic(self.state)
                elif action in ("auto_on", "auto_off"):
                    self.state.update(auto=action == "auto_on")
                else:
                    try:
                        return self._run_job(action, task_id, version, feedback, prepare, engine)
                    except (homework_codex.Cancelled, homework_models.EngineUnavailable):
                        self.jobs.pause(self.group)
                        # The batch can resume from the last committed version.
                        # In particular, an expired login must not invalidate prior results.
                        preferences.pause_automatic(self.state)
                        _save(self.index, self.state)
                        raise
                _save(self.index, self.state)
        except Timeout:
            raise RuntimeError("其他窗口正在处理待办，请稍后再试。") from None

    def _local(self, action, task_id, version, feedback):
        """Local-only edits use the account writer lock, even when the network is unavailable."""
        task = self.state["tasks"].get(task_id)
        if not task or not version or version != task["version"]:
            raise ValueError("作业版本已变化，请刷新后再试。")
        if action == "course_policy":
            if feedback not in ("inherit", "manual", "auto"):
                raise ValueError("请选择有效的课程策略。")
            if feedback == "auto" and self.state.get("engine") == "off":
                raise ValueError("请先在 AI 设置中启用生成引擎。")
            course = preferences.course_key(task)
            policies = self.state.setdefault("course_policies", {})
            if feedback == "inherit":
                policies.pop(course, None)
            else:
                policies[course] = feedback
        elif action == "task_ai":
            catalog = self.desktop_settings(self.state)["codex_models"] if self.desktop_settings else None
            choice = preferences.choice(preferences.parse_options(feedback, 1024), catalog)
            if choice != task.get("ai_override"):
                task["ai_override"] = choice
                task["version"] = uuid.uuid4().hex
        else:
            self.state["tasks"][task_id] = workspace.apply(self.root, task, action, feedback)

    def _run_job(self, action, task_id, version, feedback, prepare, engine):
        if action == "submit":
            validate_submission(self.live, self.state["tasks"].get(task_id), version)
        elif action not in ("sync", "auto_sync", "prepare_selected", "restore", "reconcile", "generate", "generate_text", "revise", "resume", "reuse", "queued"):
            raise ValueError("未识别的待办操作。")
        if self.lms.account() != self.account:
            raise PermissionError("登录账号已变化，请重新登录。")
        if action in ("sync", "auto_sync", "prepare_selected"):
            selection = None
            if action == "prepare_selected":
                selection = task_id
                validate_selection(selection, self.state["tasks"])
            self._sync(prepare, engine, selection, automatic=action == "auto_sync")
            self._check_cancel()
            return
        task = self.state["tasks"].get(task_id)
        if not task or not version or task["version"] != version:
            raise ValueError("页面版本过期，请查看最新作业。")
        if action == "reconcile":
            self._reconcile(task)
        elif action == "restore":
            self._restore(task, feedback)
        elif action == "submit":
            self._submit(task)
        elif action in ("resume", "reuse", "queued"):
            if not task["can_generate"] or task["status"] not in ("ready", "blocked", "error", "generated"):
                raise ValueError("该作业当前不可恢复。")
            queued = action == "queued"
            job = self.jobs.open(task, reuse=action == "reuse", group="desktop-" + self.group if queued else None)
            options = job.read("options") or {}
            if action == "reuse":
                if workspace.files_changed(self.root, task):
                    raise ValueError("本地交付文件已变化，请重新生成。")
                options["feedback"] = "\n".join(filter(None, (options.get("feedback"), feedback.strip())))
            self._check_cancel()
            a = self._refresh(task)
            self._prepare(a, {}, True, job.row["profile"]["engine"], force=True,
                          job=job, reuse=action == "reuse", **options)
        elif action in ("generate", "generate_text", "revise"):
            if not task["can_generate"] or task["status"] not in ("ready", "blocked", "error", "generated"):
                raise ValueError("该作业当前无法重新生成。")
            if not self._profile(task, engine):
                raise ValueError("请先配置生成引擎。")
            transcribed = action == "generate_text"
            indices = []
            if action == "revise":
                indices, feedback, transcribed = preferences.revision(feedback, len(task["files"]))
            elif feedback.strip():
                indices = list(range(len(task["files"])))
            self._check_cancel()
            a = self._refresh(task)
            self._prepare(a, {}, True, engine, feedback=feedback.strip(), force=True,
                          transcribed=transcribed, indices=indices)

    def _refresh(self, task) -> Assignment:
        current = next((t for t in self.lms.todos() if t.id == task["id"]), None)
        if not current:
            self._store(task, "inactive", "已移出平台待办，不再处理。")
            raise ValueError(task["message"])
        a = self.lms.detail(current)
        if a.restriction() or a.revision != task["revision"]:
            raise ValueError(a.restriction() or "作业要求已更新，请同步后查看最新内容。")
        return a

    def _restore(self, task, version):
        if task["status"] not in ("blocked", "generated") or not task["can_generate"]:
            raise ValueError("当前状态不能恢复历史版本。")
        prior = next((v for v in task.get("history", []) if v["version"] == version), None)
        if (not prior or prior["status"] != "generated" or
                prior.get("content_revision") != task.get("content_revision") or _input_hashes(prior) != _input_hashes(task)):
            raise ValueError("历史版本与当前要求不匹配，请重新生成。")
        a = self._refresh(task)
        recovered = dict(task, runs=[], finalized=False, pdf_sources={}, edited_report=None)
        recovered.pop("before_conflict", None)
        recovered.update(prior)
        recovered["inputs"] = task["inputs"]  # Identical originals may have been re-fetched beside an edit.
        _verified_files(self.root / a.id, recovered)
        issues = delivery_issues(a.instructions + "\n" + task.get("requirements_text", ""),
                                 [Path(f) for f in recovered["files"]])
        if issues:
            raise ValueError(issues[0])
        recovered.update(history=[v for v in _history(task, self.root) if v["version"] != version],
                         version=uuid.uuid4().hex, last_error="")
        self._store(recovered, "generated", "已恢复所选版本，可查看或继续修改。")

    def _reconcile(self, task):
        """Only GET the student's records. Absence is never permission to replay a write."""
        if task["kind"] != "homework":
            raise ValueError("只有作业可以核对提交记录。")
        course_id, activity_id = map(number, task["id"].split("-"))
        a = Assignment(course_id, activity_id, task["course"], task["title"], task["kind"], task["due_at"])
        rows = self.lms.submissions(a, self.account)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("平台提交记录格式异常，请到畅课核实。")
        returned = any(_returned(row) and str(row.get("id")) == task.get("receipt") for row in rows)
        official = [row for row in rows if row.get("is_draft") is False and row.get("submitted_at")
                    and row.get("id") and not _returned(row)]
        if returned:
            # An older submission in the same history cannot confirm the returned version.
            official = []
        elif task.get("receipt"):
            official.sort(key=lambda row: str(row["id"]) != task["receipt"])
        expected = task.get("expected_uploads")
        verified = None
        if expected:
            for row in official:
                uploads = row.get("uploads")
                if not isinstance(uploads, list) or not all(isinstance(u, dict) and u.get("id") for u in uploads):
                    continue
                ids = [number(u["id"]) for u in uploads]
                if sorted(ids) == sorted(expected):
                    verified = row
                    break
        task["platform_checked_at"] = now()
        if official:
            receipt = str(number((verified or official[0])["id"]))
            task.update(platform_status="submitted", platform_receipt=receipt)
            if expected and not verified:
                task["platform_status"] = "unverified"
                self._store(task, "uncertain", "畅课已有正式提交，附件与本次交付未匹配，请核对平台原件。")
                return
            task.update(receipt=receipt, can_generate=False)
            note = "已核对本次附件和平台回执 " if verified else "畅课已有正式提交，未比对本地文件。回执 "
            self._store(task, "submitted", note + receipt)
            return
        draft = any(row.get("is_draft") is True for row in rows)
        unresolved = task["status"] in ("uncertain", "submitting", "submitted")
        task["platform_status"] = "draft" if draft else "unverified" if rows or unresolved else "pending"
        note = ("平台仅有草稿，尚未确认正式提交。" if draft else "平台未返回可核实的正式提交记录。")
        if returned:
            note = "平台显示上次提交已退回或撤销。"
        if unresolved:
            self._store(task, "uncertain", note + "请在畅课核实，不会自动重试。")
        else:
            self._store(task, task["status"], note)

    def _sync(self, prepare, engine, selection=None, *, automatic=False):
        self._course_snapshots = {}
        self._check_cancel()
        self.progress("正在读取畅课待办")
        todos = sorted(self.lms.todos(), key=lambda a: a.due_at or "9999")
        self._check_cancel()
        active = {a.id for a in todos}
        tasks = self.state["tasks"]
        previous = self.state.get("sync_snapshot", {}).get("tasks", {})
        for task in tasks.values():
            if task["status"] == "submitting":
                self._store(task, "uncertain", "上次提交中断，请在畅课核对，不会自动重试。")
            if task["id"] not in active and task["status"] not in ("submitted", "uncertain", "inactive"):
                self._store(task, "inactive", "已移出平台待办，保留历史文件。")
            if task["status"] == "submitted" and task["id"] not in active:
                task["recheck_receipt"] = True
        for a in todos:
            if a.id not in tasks:
                tasks[a.id] = _task(a, self.root / a.id)
        _save(self.index, self.state)
        # First finish all homework downloads. Large courseware and AI jobs come later.
        queue = []
        for i, todo in enumerate(todos, 1):
            self._check_cancel()
            self.progress(f"同步附件 {i}/{len(todos)} · {todo.title}")
            task = tasks[todo.id]
            if task["status"] in ("submitted", "uncertain"):
                # A reappearing todo is not by itself evidence that the teacher returned it.
                # Older indexes have no flag, so use their last successful todo snapshot.
                if task.get("recheck_receipt", task["status"] == "submitted" and todo.id not in previous):
                    self.progress("核对重新出现的作业 · " + todo.title)
                    try:
                        self._reconcile(task)
                        task["recheck_receipt"] = False
                    except (requests.RequestException, ValueError, RuntimeError, PermissionError) as exc:
                        task.update(recheck_receipt=True, platform_status="unverified")
                        self._store(task, "uncertain", "待办重新出现，暂时无法读取回执，下次同步将再次核对。" + message(exc))
                continue
            try:
                a = self.lms.detail(todo)
                self._materials(a)
                queue.append(a)
            except homework_codex.Cancelled:
                raise
            except Exception as exc:
                if self._has_progress(task):
                    task.update(sync_error=True, last_error="同步失败，已保留上一版。" + message(exc))
                else:
                    self._store(task, "error", message(exc))
        courses = {}
        for a in queue:
            self._check_cancel()
            if not a.restriction() and a.course_id not in courses:
                self.progress("同步课件 · " + a.course)
                courses[a.course_id] = self._courseware(a.course_id)
        self._record_updates(active, queue)
        self.state["last_sync"] = now()
        _save(self.index, self.state)
        pending = []
        for a in queue:
            task = tasks[a.id]
            if task["status"] != "ready" or task.get("sync_error"):
                continue
            if selection is not None and selection.get(a.id) != task["version"]:
                continue
            if prepare:
                if task.get("personal"):
                    continue
                if automatic and not preferences.automatic(self.state, task):
                    continue
                if selection is None and preferences.policy(self.state, task) == "manual":
                    continue
            pending.append(a)
        batch = {}
        if prepare:
            current = self.jobs.read()
            for a in pending:
                task = tasks[a.id]
                old = current.get(a.id, {})
                if old.get("version") == task["version"] and (
                        old.get("status") in ("running", "queued") or automatic and old.get("status") in ("paused", "failed")):
                    continue
                try:
                    profile = self._profile(task, engine)
                    if profile and not a.restriction():
                        batch[a.id] = self.jobs.enqueue(task, profile, group=self.group, replace=not automatic)
                except ValueError as exc:
                    self._store(task, "ready", message(exc))
        try:
            for i, a in enumerate(pending, 1):
                self._check_cancel()
                if a.restriction():
                    self._store(tasks[a.id], "blocked", a.restriction())
                    continue
                if prepare:
                    job = batch.get(a.id)
                    if not job:
                        continue
                    self.queue(a.id, i, len(pending))
                    if self.jobs.read().get(a.id, {}).get("uid") != job.row["uid"]:
                        continue  # The student removed this waiting entry.
                self._prepare(a, courses, prepare, engine, job=batch.get(a.id))
        finally:
            if batch:
                self.jobs.pause(self.group)
        if selection is not None and len(selection) != len(pending):
            raise ValueError(f"已跳过 {len(selection) - len(pending)} 项已变化或不可生成的作业，请查看最新状态。")

    def _observe_courseware(self, cid, items):
        self._course_snapshots[str(cid)] = {
            str(item.id): {"name": item.name, "revision": item.key} for item in items if item.allowed
        }

    def _record_updates(self, active, queue):
        """Only compare complete observations. Failed reads must not manufacture changes."""
        previous = self.state.get("sync_snapshot", {})
        before = previous.get("tasks", {})
        old_courses = previous.get("courseware", {})
        current = {key: row for key, row in before.items() if key in active}
        timestamp = now()
        events = []

        def emit(kind, task_id, entry, detail):
            events.append(dict(id=uuid.uuid4().hex, kind=kind, task_id=task_id, at=timestamp,
                               course_id=entry["course_id"], course=entry["course"],
                               title=entry["title"], detail=detail))

        for a in queue:
            entry = dict(course_id=a.course_id, course=a.course, title=a.title, due_at=a.due_at,
                         description=fingerprint((a.title, a.description)), attachments=a.attachment_revision)
            current[a.id] = entry
            old = before.get(a.id)
            if not old:
                if previous:
                    emit("new", a.id, entry, "新增待办")
                continue
            if old["due_at"] != a.due_at:
                emit("deadline", a.id, entry, f"截止时间从 {old['due_at'] or '未设置'} 改为 {a.due_at or '未设置'}")
            if old["description"] != entry["description"]:
                emit("description", a.id, entry, "作业标题或正文已更新")
            if old["attachments"] != entry["attachments"]:
                emit("attachments", a.id, entry, "作业附件已更新")
        for key, row in before.items():
            if key not in active:
                emit("removed", key, row, "已移出畅课待办，请核对提交状态")
        names = {str(a.course_id): a.course for a in queue}
        for cid, items in self._course_snapshots.items():
            if cid not in old_courses:
                continue  # First successful scan of this course is its baseline.
            for uid, meta in items.items():
                old = old_courses[cid].get(uid)
                if old == meta:
                    continue
                entry = dict(course=names[cid], course_id=int(cid), title=meta["name"])
                emit("courseware_changed" if old else "courseware_added", "", entry,
                     "课件已更新" if old else "新增课件")
        self.state["sync_snapshot"] = dict(tasks=current, courseware={**old_courses, **self._course_snapshots})
        self.state["updates"] = (events + self.state.get("updates", []))[:150]

    def _attachment(self, folder, file, old):
        """Never let the LMS size-only shortcut reuse or replace a locally edited attachment."""
        target = folder / "资料"
        relative = Path(file.key) / file.name
        for name, digest in old.get("inputs", {}).items():
            previous = folder / name
            if (previous.parts[-2:] != relative.parts or not previous.is_relative_to(target)
                    or previous.resolve() != previous):
                continue
            if previous.is_file() and previous.stat().st_size and _hash(previous) == digest:
                target = previous.parent.parent
                return self.lms.download(file, target)
        if (target / relative).exists():
            target = target / uuid.uuid4().hex
        return self.lms.download(file, target)

    def _has_progress(self, task):
        if task.get("files"):
            return True
        if task.get("status") not in ("blocked", "ready"):
            return False
        row = self.jobs.read().get(task["id"])
        return bool(row and row["version"] == task["version"])

    def _materials(self, a):
        old = self.state["tasks"][a.id]
        folder = self.root / a.id
        folder.mkdir(exist_ok=True)
        if folder.is_symlink() or (folder / "资料").is_symlink():
            raise ValueError("作业目录不能是符号链接。")
        task = _task(a, folder)
        # Local inputs and user preferences belong to the activity, not one set of instructions.
        task.update(personal=old.get("personal", []), ai_override=old.get("ai_override"))
        task["platform_has_images"] = task["has_images"]
        task["has_images"] |= homework_engines.has_images(task["personal"])
        paths, errors = [], []
        for file in a.attachments:
            self._check_cancel()
            try:
                paths.append(self._attachment(folder, file, old))
            except Exception as exc:
                errors.append(message(exc))
        task["materials"] = [str(p.relative_to(folder)) for p in paths]
        task["inputs"] = {name: _hash(path) for name, path in zip(task["materials"], paths)}
        if old.get("inputs") == task["inputs"] and "requirements_text" in old:
            task["requirements_text"] = old["requirements_text"]
        else:
            task["requirements_text"] = homework_evidence.extract_requirements(paths)
        same_content = old.get("content_revision") == a.content_revision
        if "content_revision" not in old:
            # Migrate older indexes on their next sync, including an intervening deadline edit.
            same_content = (old["title"], old["kind"], old["description"], _input_hashes(old)) == (
                a.title, a.kind, a.description, _input_hashes(task))
        if a.restriction():
            if old.get("files"):
                # Retain the previous delivery for local inspection even after closing.
                task.update({k: old[k] for k in ("files", "hashes", "preview", "model", "history", "runs",
                                                 "finalized", "engine", "checks", "pdf_sources") if k in old})
            self._store(task, "blocked", a.restriction())
        elif errors and self._has_progress(old):
            old["last_error"] = "部分附件下载失败，保留上一版，请重新同步。"
            old["sync_error"] = True
            _save(self.index, self.state)
        elif errors:
            task["checks"] = errors
            self._store(task, "error", "部分附件下载失败，暂停生成。")
        elif (same_content
              and old.get("can_generate") and old["status"] in ("generated", "blocked", "ready")
              and _input_hashes(old) == _input_hashes(task)):
            # Do not spend model tokens or replace generated work on every timer tick.
            if old.pop("sync_error", False):
                old["last_error"] = ""
            if old["revision"] != a.revision or old.get("inputs") != task["inputs"]:
                # Invalidate old UI/submit confirmations even for a deadline edit.
                # Keep a matching generation checkpoint only after comparing content
                # and all input hashes above. Restore rechecks the actual files again.
                version = uuid.uuid4().hex
                self.jobs.rebind(old, version)
                old.update(due_at=a.due_at, course=a.course, revision=a.revision, version=version, updated_at=now(),
                           materials=task["materials"], inputs=task["inputs"])
            old.update(content_revision=a.content_revision, has_images=task["has_images"] or old.get("has_images", False),
                       course_id=a.course_id, requirements_text=task["requirements_text"])
            old.setdefault("platform_has_images", task["platform_has_images"])
        else:
            self._store(task, "ready", "资料已同步，等待生成。")

    def _courseware(self, cid):
        paths, warnings = [], []
        try:
            items = self.lms.courseware(cid)
            self._observe_courseware(cid, items)
            items = [f for f in items if f.allowed and readable_courseware(f.name, f.size)]
            manifest = ManifestManager(self.download_dir)
            for i, file in enumerate(items, 1):
                self._check_cancel()
                identity = (self.account, cid, file.id, file.name, file.size, file.modified)
                try:
                    cached = manifest.find(*identity)
                    if cached is None:
                        self.progress(f"同步课件 {i}/{len(items)} · {file.name}")
                        target = self.root / "课件" / str(cid)
                        # An unverified copy may contain local edits, even at the same size.
                        if (target / file.key / file.name).exists():
                            target = target / uuid.uuid4().hex
                        cached = self.lms.download(file, target)
                        manifest.register(*identity, cached)
                    paths.append(cached)
                except Exception as exc:
                    warnings.append(f"课件 {file.name} 未同步：{message(exc)}")
        except homework_codex.Cancelled:
            raise
        except Exception as exc:
            warnings.append("课件同步失败：" + message(exc))
        return paths, warnings

    def _profile(self, task, engine, state=None):
        state = self.state if state is None else state
        selected = task.get("ai_override") if self.use_task_ai else None
        if self.desktop_settings:
            picked = preferences.effective(task, self.desktop_settings(state))
            if not picked["ready"]:
                raise ValueError(picked["error"])
            engine, model, effort = picked["engine"], picked["model"], picked["effort"]
        elif selected:
            picked = preferences.choice(selected)
            engine, model, effort = picked["engine"], picked["model"], picked["effort"]
        elif engine == "codex":
            model, effort = self.codex_override or homework_models.settings(state)
        elif engine in homework_engines.NAMES:
            model, effort = self.engine_override or homework_engines.settings(engine, state)
        elif engine == "api":
            model, effort = self.api_override or (state.get("api_model", ""), state.get("api_effort", ""))
        else:
            return None
        if engine == "api":
            model = model or state.get("api_model") or homework_ai.ai_model()
            if not model:
                return None
            model, effort = preferences.api_choice(model, effort)
            label = " · ".join(filter(None, (model, effort)))
        elif engine == "codex":
            label = homework_codex.label(model, effort)
        else:
            label = homework_engines.label(engine, model, effort)
        vision = preferences.visual_settings(state)
        return dict(engine=engine, model=model, effort=effort, label=label,
                    endpoint=homework_jobs.digest(homework_ai._endpoint()) if engine == "api" else "",
                    vision=preferences.visual(engine, {"vision": vision}),
                    image=homework_lab.lab_capabilities(image=state.get("lab_image"))["image"],
                    repairs=state.get("repairs", 0))

    def _prepare(self, a, courses, prepare, engine, feedback="", force=False, transcribed=False, indices=(),
                 job=None, reuse=False):
        task = self.state["tasks"][a.id]
        if not prepare:
            self._store(dict(task, checks=list(courses[a.course_id][1])), "ready",
                        delivery_limit(a.instructions) or "资料已同步，等待 AI 生成。")
            return
        options = dict(feedback=feedback, transcribed=transcribed, indices=list(indices))
        if job is None:
            profile = self._profile(task, engine)
            if not profile:
                raise ValueError("请先配置生成引擎。")
            job = self.jobs.enqueue(task, profile, group=self.group, replace=True, options=options)
        else:
            profile = job.row["profile"]
            engine = profile["engine"]
            if engine not in homework_engines.ENGINES:
                raise ValueError("已保存的引擎无效。")
            if engine == "api" and profile["endpoint"] != homework_jobs.digest(homework_ai._endpoint()):
                raise ValueError("兼容 API 地址已变化，不能继续原请求。")
            if self.desktop_settings:
                configured = preferences.effective(dict(task, ai_override={
                    k: profile[k] for k in ("engine", "model", "effort")}), self.desktop_settings(self.state))
                if not configured["ready"]:
                    raise ValueError(configured["error"])
            if preferences.visual(engine, {"vision": preferences.visual_settings(self.state)}) != profile["vision"]:
                raise ValueError("图片授权或可用性已变化，请重新生成。")
            if profile["image"] != homework_lab.lab_capabilities(
                    image=self.state.get("lab_image"))["image"]:
                raise ValueError("实验镜像已变化，请重新生成。")
        # Resolve after routing. Queued work starts with the current preferences.
        # Do not mix an interrupted draft and new instructions on a silent resume.
        writing = homework_skill_library.selection(self.root, profile["engine"])
        signature = homework_jobs.digest([writing.prompt, writing.items])
        # Older started jobs always used the bundled guide with no personal prompt.
        saved = job.row.get("writing")
        if not reuse and job.row["attempt"] and (
                saved != signature if saved else writing != homework_skill.defaults()):
            raise ValueError("总提示词或适用的 Skill 已变化，请重新生成或复用已验证的实验结果。")
        job.start(reuse=reuse, options=options, writing=signature)
        try:
            self._generate(a, courses, job, profile, feedback, force, transcribed, indices, writing)
            current = self.state["tasks"][a.id]
            failed = current.get("last_error") or current.get("sync_error") or current["status"] != "generated"
            if failed:
                job.update(status="failed", version=current["version"],
                           message=current.get("last_error") or current.get("message", ""),
                           draft=job.row.get("draft", "") if job.row.get("render_interrupted") else "")
            else:
                job.stage("已完成", status="done", version=current["version"], message="作业文件已生成。")
        except (homework_codex.Cancelled, homework_models.EngineUnavailable) as exc:
            job.update(status="paused", message=message(exc))
            raise
        except Exception as exc:
            job.update(status="failed", message=message(exc))
            raise

    def _generate(self, a, courses, job, profile, feedback, force, transcribed, indices, writing):
        engine = profile["engine"]
        folder = self.root / a.id
        if force:
            self._materials(a)
            current = self.state["tasks"][a.id]
            if a.restriction() or current["status"] == "error" or current.get("sync_error"):
                return
            courses[a.course_id] = self._courseware(a.course_id)
        task = self.state["tasks"][a.id].copy()
        courseware, warnings = courses[a.course_id]
        output = None
        try:
            self._check_cancel()
            self.progress("正在生成 · " + a.title)
            attachments = _paths(folder, task["materials"])
            personal = workspace.personal_paths(self.root, task) if force else []
            # An earlier edit may have replaced the current version. Pin the original
            # selection instead of sending a different file now occupying the same index.
            if indices and job.row.get("basis"):
                basis = job.read("basis")
                # A manually edited draft may have been archived under another name,
                # or excluded from history. revision_paths still enforces the same
                # assignment's delivery directory. The signature below pins every byte.
                if not isinstance(basis, list) or len(basis) != len(indices) or not job.row.get("signature"):
                    raise ValueError("原来选择的文件记录不完整，请重新生成。")
                previous = workspace.revision_paths(self.root, dict(task, files=basis), list(range(len(basis))))
            else:
                previous = workspace.revision_paths(self.root, task, indices) if indices else []
            materials = [*attachments, *personal, *previous]
            if homework_engines.has_images([*attachments, *personal]) and engine != "codex":
                self.state["tasks"][a.id]["has_images"] = task["has_images"] = True
            job.stage("准备输入")
            signature = homework_jobs.digest([a.content_revision, [(p.name, _hash(p)) for p in materials],
                                               [(p.name, _hash(p)) for p in courseware]])
            if job.row.get("signature", signature) != signature:
                raise ValueError("实验输入或课件已变化，请重新生成。")
            if previous and not job.row.get("basis"):
                job.checkpoint("basis", [task["files"][i] for i in indices], signature=signature)
            job.update(signature=signature, render_interrupted=False)
            task.update(version=uuid.uuid4().hex, preview="", files=[], checks=list(warnings), engine=engine,
                        last_error="", hashes={}, runs=[], finalized=False)
            included, assignment_parts, scanned = set(), [], set()
            context, notes = build_context(attachments, courseware, a.title + " " + a.description,
                                           personal=personal, previous=previous,
                                           included=included, assignment_parts=assignment_parts, scanned=scanned)
            # The student's own examples, code and old reports are not assignment rules.
            requirements = "\n".join([a.instructions, *assignment_parts])
            task["checks"].extend(notes)
            if scanned.intersection(materials):
                # A previous scan only needs transcription while that specific file is selected.
                current = self.state["tasks"][a.id]
                if scanned.intersection(attachments):
                    current["platform_has_images"] = task["platform_has_images"] = True
                if scanned.intersection([*attachments, *personal]):
                    current["has_images"] = task["has_images"] = True
                if profile["vision"] == "text" and not (transcribed and feedback.strip()):
                    current["scanned_files"] = [str(p.relative_to(folder)) for p in previous if p in scanned]
                    raise ValueError("作业 PDF 无可读取文字，尚未调用模型。请核对扫描件并转录要求后再生成。")
            images, visual_note, covered = homework_vision.prepare(
                engine, materials, scanned=scanned, transcribed=transcribed,
                native=profile["vision"] == "native", ocr=profile["vision"] == "ocr")
            if visual_note:
                context += "\n" + visual_note
            homework_engines.check_images(engine, [p for p in materials if p not in covered],
                                          "" if covered and "[图片未开放" not in a.description else a.description,
                                          transcribed, feedback)
            if transcribed:
                task["checks"].append("已使用本人核对的图片转录内容，请核实文字与原图一致。")
                feedback = "本人核对的图片转录及补充说明：\n" + feedback
            required_data = [path for path in [*personal, *previous] if path not in included and path not in covered]
            if engine != "codex":
                for path in required_data:
                    if transcribed and (homework_engines.has_images([path]) or path in scanned):
                        continue
                    raise ValueError(f"未能读取所选文件「{path.name}」，尚未调用模型。请转为可读格式、缩小文件或取消选择。")
            native_attachment = engine == "codex" and homework_engines.has_images(attachments)
            if (not covered and not native_attachment and not a.description and "【作业附件" not in context
                    and not feedback and not (personal or previous)):
                raise ValueError("未读到作业要求，请补充说明后再生成。")
            if task["checks"]:
                context += "\n材料读取提示\n" + "\n".join(task["checks"])
            if previous:
                context = ("基于本次选用的现有文件继续修改，保留已有实现、手动修改及未要求改动的部分。"
                           "以当前文件为准，返回完整可交付版本。无法读取的内容要明确标出。\n" + context)
                task["checks"].append("基于本机文件修改：" + "、".join(p.name for p in previous))
            if personal:
                context = ("本人实验材料是学生提供的记录，不代表本次实际运行。请按题目分析，"
                           "区分提供的数据、本次实测和推断。\n" + context)
                task["checks"].append(f"使用个人材料 {len(personal)} 份。")
            target = folder / "交付" / (datetime.now(CST).strftime("%Y%m%d-%H%M%S-") + task["version"][:8])
            if target.resolve() != target:
                raise ValueError("交付目录不能是符号链接。")
            target.mkdir(parents=True)
            output = target
            self._check_cancel()
            args = dict(title=a.title, course=a.course, description=a.description, context=context,
                        materials=materials, output=output, feedback=feedback, template_sources=attachments)
            task["skill"] = writing.label()
            if engine not in homework_engines.ENGINES:
                raise ValueError("生成引擎无效。")
            task["model"] = profile["label"]
            args.update(model=profile["model"], effort=profile["effort"], job=job,
                        verification_guide=task.get("requirements_text", ""),
                        repairs=homework_jobs.repair_limit(profile["repairs"]), cancel=self.cancel)
            if transcribed:
                args["materials"] = [p for p in materials if not homework_engines.has_images([p])]
                required_data = [p for p in required_data if p in args["materials"] and p not in scanned]
            if engine == "codex":
                args.update(progress=self.progress, required_data=required_data, images=images, image=profile["image"])
                generate = homework_codex.generate
            else:
                args.update(images=images, image=profile["image"])
                if engine in homework_engines.NAMES:
                    args.update(engine=engine, progress=self.progress, transcribed=transcribed,
                                vision_covered=covered,
                                api_key={"deepseek": self.deepseek_key, "gemini": self.gemini_key}.get(engine))
                    generate = homework_engines.generate
                else:
                    generate = homework_ai.generate
            # Only the on-disk snapshot has the marker. A normal result, failure
            # or cancellation replaces it atomically with the new or prior version.
            original = self.state["tasks"][a.id]
            if original["status"] == "ready":
                _save(self.index, dict(self.state, generating=dict(id=a.id, version=original["version"],
                                                                 model=task["model"])))
            with homework_usage.track(self.root, a.id), homework_skill.use(writing):
                result = generate(**args)
            self._check_cancel()
            if not result["files"] and original.get("files"):
                raise ValueError("未获得新的交付文件。" + " ".join(result["checks"])[:300])
            task["preview"] = result["preview"]
            task.pop("edited_report", None)
            task.pop("before_conflict", None)
            task["pdf_sources"] = result.get("pdf_sources", {})
            task["runs"] = result.get("runs", [])
            task["checks"].extend(result["checks"])
            task["files"] = [str(p.relative_to(folder)) for p in result["files"]]
            files = _paths(folder, task["files"])
            task["hashes"] = {p.name: _hash(p) for p in files}
            task.pop("scanned_files", None)
            task["history"] = _history(original, self.root)
            issues = delivery_issues(requirements, files)
            if issues:
                task["checks"].extend(issues)
                self._store(task, "blocked", issues[0])
            elif not result["complete"] or not files or not task["preview"].strip():
                self._store(task, "blocked", "作业尚未完成，请查看生成提示并补充所缺信息。")
            else:
                task["version"] = fingerprint([task["version"], a.revision, task["inputs"], task["hashes"]])
                self._store(task, "generated", "作业文件已生成，可查看或继续修改。")
        except (homework_codex.Cancelled, homework_models.EngineUnavailable):
            raise
        except Exception as exc:
            if isinstance(exc, OSError) and job.row.get("draft"):
                job.update(render_interrupted=True)
            # Failed model calls require explicit retry, never an unattended billing loop.
            previous = self.state["tasks"][a.id]
            if previous.get("files"):
                previous["last_error"] = "未生成新版本，已保留上一版。" + message(exc)
                _save(self.index, self.state)
            else:
                self._store(task, "blocked", message(exc))
        finally:
            if output is not None:
                try:
                    output.rmdir()  # Only remove empty staging folders, never a prior delivery.
                except OSError:
                    pass

    def _submit(self, task):
        self.progress("正在核对账号、截止时间和作业文件")
        a = self._refresh(task)
        if delivery_limit(a.instructions):
            self._store(task, "blocked", delivery_limit(a.instructions))
            return
        existing = self.lms.submissions(a, self.account)
        if existing:
            task["platform_status"] = "draft" if all(row.get("is_draft") is True for row in existing) else "unverified"
            self._store(task, "blocked", "平台已有答案或草稿，已停止，以免覆盖。")
            return
        task["platform_status"] = "pending"
        folder = self.root / a.id
        try:
            # Use the exact bytes we checked, even if a file is edited during upload.
            files = _verified_files(folder, task)
            issues = delivery_issues(a.instructions + "\n" + task.get("requirements_text", ""),
                                     [Path(name) for name in files])
            if issues:
                raise ValueError(issues[0])
        except ValueError as exc:
            self._store(task, "blocked", str(exc))
            return
        self.progress("正在向畅课提交作业并核对回执")
        task["platform_status"] = "unverified"
        self._store(task, "submitting", "正在提交，请勿关闭窗口。")

        def remember_uploads(ids):
            task["expected_uploads"] = ids
            _save(self.index, self.state)

        try:
            uploader = LiveSubmission(self.lms)
            uploader.before_submit = remember_uploads
            receipt = uploader.submit(a, files, self.account)
        except Exception as exc:
            self._store(task, "uncertain", message(exc) + " 请到畅课核实，不会自动重试。")
            return
        task.update(receipt=receipt, platform_status="submitted", platform_checked_at=now())
        self._store(task, "submitted", "平台已确认提交，回执编号 " + receipt)
