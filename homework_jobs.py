"""Local, per-account journal. A checkpoint can never authorize an LMS write."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import stat
from uuid import uuid4

from filelock import FileLock, Timeout


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def regular(path):
    """State indexes, payloads and lock targets must not alias another file."""
    try:
        info = path.lstat()
        # A concurrent atomic replace can unlink the inode found by lstat
        # before the kernel reads its link count. Check the new name afresh.
        if info.st_nlink == 0 and stat.S_ISREG(info.st_mode):
            info = path.lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("任务记录或锁文件不是独立的常规文件。")
    return True


def repair_limit(count):
    if type(count) is not int or not 0 <= count <= 2:
        raise ValueError("请将自动修复次数设为 0 至 2 次。")
    return count


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.index = self.root / ".jobs.json"
        self._lock = FileLock(str(self.root / ".jobs.lock"), timeout=3)

    @property
    def lock(self):
        regular(self.root / ".jobs.lock")
        return self._lock

    def read(self):
        # Atomic replacement lets status readers proceed while a worker owns the lock.
        if not regular(self.index):
            return {}
        try:
            rows = json.loads(self.index.read_text(encoding="utf-8"))
            if isinstance(rows, dict) and all(isinstance(v, dict) and k == v.get("id")
                                              for k, v in rows.items()):
                return rows
        except (ValueError, RecursionError):
            pass
        raise ValueError("本地任务队列损坏，已停止自动生成。")

    def _save(self, rows):
        from homework_workflow import _save
        _save(self.index, rows)

    def enqueue(self, task, profile, *, group, replace=False, options=None):
        from homework_workflow import now
        key = task["id"]
        with self.lock:
            rows = self.read()
            old = rows.get(key, {})
            if old.get("version") == task["version"] and (
                    old.get("status") in {"queued", "running"} or
                    not replace and old.get("status") in {"paused", "failed"}):
                raise ValueError("此任务已有进度，请继续或先移出队列。")
            row = dict(id=key, version=task["version"], uid=uuid4().hex, group=group,
                       profile=profile, status="queued", stage="等待开始", message="",
                       label=profile["label"], updated_at=now(), attempt=0, runs=[], inputs=[])
            job = Job(self, row)
            if options:
                row["options"] = job.write(options)
            rows.pop(key, None)
            rows[key] = row
            self._save(rows)
            return job

    def rebind(self, task, version, *, report_runs=None):
        """Carry a matching checkpoint across metadata or prose changes, never start work."""
        with self.lock:
            rows = self.read()
            row = rows.get(task["id"])
            if (row and row["version"] == task["version"]
                    and row["status"] in ("paused", "failed", "done")):
                if report_runs is not None:
                    if row["status"] != "done":
                        return
                    if row.get("runs") == task.get("runs"):
                        row["runs"] = report_runs
                row["version"] = version
                self._save(rows)

    def dequeue(self, key, version):
        with self.lock:
            rows = self.read()
            row = rows.get(key)
            if (not row or row["status"] not in ("queued", "paused", "failed")
                    or row["version"] != version):
                raise ValueError("队列已变化，请刷新后再试。")
            del rows[key]
            self._save(rows)

    def pause(self, group=None, *, interrupted=False, key=None):
        from homework_workflow import now
        with self.lock:
            rows = self.read()
            changed = False
            for row in rows.values():
                if key is not None and row["id"] != key:
                    continue
                if row["status"] in ("queued", "running") and (group is None or row["group"] == group):
                    row.update(status="paused", updated_at=now(),
                               message="上次退出时未完成，请确认后继续。" if interrupted else "已暂停，等待手动继续。")
                    changed = True
            if changed:
                self._save(rows)

    def recover(self):
        regular(self.root / ".workflow.lock")
        try:
            with FileLock(str(self.root / ".workflow.lock"), timeout=0):
                self.pause(interrupted=True)
        except Timeout:
            pass  # A different desktop or CLI process is still working.

    def open(self, task, *, reuse=False, group=None):
        row = self.read().get(task["id"])
        if not row or row["version"] != task["version"]:
            raise ValueError("任务已变化，不能使用之前的进度。")
        if group and (row["group"] != group or row["status"] != "queued"):
            raise ValueError("该任务已移出队列。")
        if reuse:
            if not row.get("verified") or row["status"] in ("running", "queued"):
                raise ValueError("没有可复用的成功实验。")
        elif row["status"] not in ("queued", "paused", "failed"):
            raise ValueError("当前任务没有可恢复的阶段。")
        return Job(self, row)

    def public(self, tasks):
        rows = self.read()
        if not rows:
            return []
        result = []
        for key, row in rows.items():
            task = tasks.get(key)
            if not task:
                continue
            item = {k: row[k] for k in ("id", "status", "stage", "label", "message", "updated_at",
                                        "attempt", "inputs", "runs")}
            if (task.get("version") != row["version"] or not task.get("can_generate")
                    or task.get("status") in ("submitted", "submitting", "uncertain", "inactive")):
                item.update(status="stale", message="作业已变化，请重新生成。")
            item["engine"] = row.get("profile", {}).get("engine", "")
            item["resumable"] = item["status"] in ("paused", "failed")
            item["can_reuse"] = bool(row.get("verified") and item["status"] in ("paused", "failed", "done"))
            result.append(item)
        return result


class Job:
    """One generation attempt. Save immutable payloads before publishing their pointers."""
    def __init__(self, store, row):
        self.store, self.row = store, row

    def _folder(self):
        uid = self.row["uid"]
        if not re.fullmatch("[0-9a-f]{32}", uid):
            raise ValueError("任务编号损坏。")
        folder = self.store.root / ".experiments" / uid
        if folder.resolve() != folder:
            raise ValueError("实验目录不能是符号链接。")
        return folder

    def write(self, payload):
        from homework_workflow import _save
        folder = self._folder()
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        key = digest(payload)
        _save(folder / (key + ".json"), payload)
        return key

    def read(self, field):
        key = self.row.get(field)
        if not key:
            return None
        path = self._folder() / (key + ".json")
        if (not re.fullmatch("[0-9a-f]{64}", key) or not regular(path)
                or path.stat().st_size > 80 * 1024 * 1024):
            raise ValueError("实验记录缺失或不可读取，请重新生成。")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if key != digest(payload):
            raise ValueError("实验记录已修改，无法恢复。")
        return payload

    def update(self, **changes):
        from homework_workflow import now
        with self.store.lock:
            rows = self.store.read()
            row = rows.get(self.row["id"])
            if not row or row["uid"] != self.row["uid"] or row["status"] != self.row["status"]:
                raise ValueError("队列已变化，操作已停止。")
            row.update(updated_at=now(), **changes)
            self.store._save(rows)
            self.row = row

    def start(self, *, reuse=False, options=None, writing=None):
        changes = dict(status="running", attempt=self.row["attempt"] + 1, stage="核对资料", message="",
                       writing=writing)
        if reuse:
            changes.update(draft="", reuse=True, options=self.write(options), report_repairs=0, repair_attempts=0)
        self.update(**changes)

    def stage(self, stage, **changes):
        self.update(stage=stage, **changes)

    def checkpoint(self, field, payload, **changes):
        self.update(**{field: self.write(payload)}, **changes)
