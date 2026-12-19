"""Local deadlines, notifications and opt-in calendar export. No LMS or model requests."""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import threading
from importlib import metadata

from filelock import FileLock, Timeout

from homework_lms import CST
from homework_workflow import _save


def parse_due(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(CST) if dt.tzinfo else dt.replace(tzinfo=CST)
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def classify(task):
    """Tags are hints for planning only. They never authorize a submission."""
    title = task["title"]
    body = title + "\n" + task.get("description", "")
    optional = bool(re.search(r"选做|自愿完成|(?:无需|不需要|不用)(?:在线|在畅课|网上)?提交", title)
                    or "无需提交" in task.get("message", ""))
    groups = [
        ("线下交付", r"双面打印|纸质(?:版|报告|材料)?|线下提交|打印.{0,16}提交"),
        ("小组协作", r"小组|组队|团队|组员|分组完成"),
        ("答辩演示", r"现场演示|答辩|课堂汇报|上台演示"),
        ("硬件实测", r"开发板|示波器|硬件实测|上板验证|实物演示|传感器采集"),
        ("指定模板", r"模板|答题纸|指定格式"),
        ("需打包", r"压缩包|打包|\.zip\b"),
    ]
    tags = [label for label, pattern in groups if re.search(pattern, body, re.I)]
    if task["kind"] != "homework":
        tags.insert(0, {"questionnaire":"问卷", "exam":"考试", "quiz":"测验", "discussion":"讨论"}.get(task["kind"], "学习活动"))
    if optional:
        tags.insert(0, "选做 / 免交")
    due = parse_due(task.get("due_at"))
    active = task["status"] not in ("inactive", "submitted") and task.get("platform_status") != "submitted"
    return {"optional": optional, "tags": tags, "active": active,
            "day": due.date().isoformat() if due else "", "time": due.strftime("%H:%M") if due else ""}


def enrich(tasks, now):
    for task in tasks:
        task["plan"] = classify(task)
    counts = Counter(t["plan"]["day"] for t in tasks
                     if t["plan"]["day"] and t["plan"]["active"] and not t["plan"]["optional"])
    for task in tasks:
        plan = task["plan"]
        due = parse_due(task.get("due_at"))
        days = (due.date() - now.date()).days if due else None
        plan.update(days=days, upcoming=bool(due and due > now and days <= 7),
                    overdue=bool(due and due <= now), same_day=counts[plan["day"]])


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _ical_text(text):
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(text)).replace("\\", "\\\\").replace(
        ";", "\\;").replace(",", "\\,")


def _fold(line):
    # RFC 5545 folds at octets, without splitting a UTF-8 character.
    part = bytearray()
    for char in line:
        data = char.encode()
        if len(part) + len(data) > 75:
            yield bytes(part)
            part = bytearray(b" ")
        part.extend(data)
    yield bytes(part)


def calendar_bytes(tasks, account, now=None):
    now = now or datetime.now(CST)
    utc = lambda dt: dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Changke Fetch//Course Deadlines//ZH",
             "CALSCALE:GREGORIAN", "X-WR-CALNAME:荔园畅课"]
    count = 0
    for task in tasks:
        plan, due = classify(task), parse_due(task.get("due_at"))
        if not plan["active"] or plan["optional"] or not due or due <= now:
            continue
        count += 1
        uid = _digest(f'{account}/{task["id"]}')[:32]
        revision = parse_due(task.get("updated_at")) or now
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}@changke.local", "DTSTAMP:" + utc(now),
                      "LAST-MODIFIED:" + utc(revision), "DTSTART:" + utc(due), "TRANSP:TRANSPARENT",
                      "SUMMARY:" + _ical_text(task["title"] + " 截止"), "DESCRIPTION:" + _ical_text(task["course"])])
        for hours in (72, 24):
            if (due - now).total_seconds() > hours * 3600:
                lines.extend(["BEGIN:VALARM", f"TRIGGER:-PT{hours}H", "ACTION:DISPLAY", "DESCRIPTION:作业即将截止", "END:VALARM"])
        lines.append("END:VEVENT")
    if not count:
        raise ValueError("暂无需要导出的未来截止事项。")
    lines.append("END:VCALENDAR")
    return b"\r\n".join(part for line in lines for part in _fold(line)) + b"\r\n", count


def diagnostics():
    # Explicit allowlist. Never include environment, account, paths, free text or model output.
    versions = {}
    for package in ("pywebview", "playwright", "requests", "python-docx", "filelock", "Pillow"):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = "unknown"
    return json.dumps(dict(application="Changke Fetch 1.4.0", platform=sys.platform,
                           architecture=platform.machine(), python=platform.python_version(),
                           packaged=bool(getattr(sys, "frozen", False)), dependencies=versions),
                      indent=2, ensure_ascii=False)


def _notify(message):
    """Only a generic summary is shown on the lock screen."""
    if sys.platform == "win32":
        # Fixed script, no assignment content, no shell or user profile.
        executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = """Add-Type -AssemblyName System.Windows.Forms
        Add-Type -AssemblyName System.Drawing
        $n = New-Object System.Windows.Forms.NotifyIcon
        $n.Icon = [System.Drawing.SystemIcons]::Information
        $n.Visible = $true
        $n.ShowBalloonTip(3500, 'Changke Fetch', $env:CHANGKE_NOTICE, [System.Windows.Forms.ToolTipIcon]::Info)
        Start-Sleep -Seconds 4
        $n.Dispose()"""
        subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-Command", script],
                       env={**{k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "USERPROFILE", "APPDATA",
                            "LOCALAPPDATA", "WINDIR", "PATH") if k in os.environ}, "CHANGKE_NOTICE": message}, creationflags=subprocess.CREATE_NO_WINDOW,
                       capture_output=True, timeout=12, check=True)
    elif sys.platform.startswith("linux") and shutil.which("notify-send"):
        subprocess.run(["notify-send", "--app-name=荔园畅课助手", "荔园畅课助手", message],
                       timeout=8, capture_output=True, check=True)
    else:
        raise OSError("No notification service")


class Reminders:
    """Per-account delivery ledger. Keys include exact due date, so rescheduling re-arms them."""

    def __init__(self, root):
        self.path = root / ".reminders.json"
        self.lock = FileLock(str(root / ".reminders.lock"), timeout=1)
        self.failed = False

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        if not isinstance(data, dict) or type(data.get("enabled", False)) is not bool:
            return {}
        for key in ("updates", "sent"):
            rows = data.get(key, [])
            if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
                return {}
        return data

    def enable(self, enabled):
        if type(enabled) is not bool:
            raise ValueError
        with self.lock:
            data = self._read()
            data["enabled"] = enabled
            _save(self.path, data)
            self.failed = False

    def _dispatch(self, message):
        try:
            _notify(message)
            self.failed = False
        except (OSError, subprocess.SubprocessError):
            self.failed = True

    def check(self, board, now):
        try:
            with self.lock:
                data = self._read()
                enabled = data.get("enabled", False)
                board["reminders"] = enabled
                board["reminder_warning"] = self.failed
                if board.get("busy") or board.get("error") or not board.get("last_sync"):
                    return
                due_keys, notices = set(), 0
                sent = set(data.get("sent", []))
                for t in board["tasks"]:
                    due = parse_due(t.get("due_at"))
                    if not due or not t["plan"]["active"] or t["plan"]["optional"]:
                        continue
                    hours = (due - now).total_seconds() / 3600
                    if 0 < hours <= 72:
                        key = _digest(f'{t["id"]}/{due.isoformat()}/{24 if hours <= 24 else 72}')
                        due_keys.add(key)
                        notices += int(key not in sent)
                updates = [str(item["id"]) for item in board.get("updates", [])]
                new = set(updates) - set(data.get("updates", updates))
                if enabled and (notices or new):
                    message = "，".join(filter(None, (f"{notices} 项任务即将截止" if notices else "",
                                      f"{len(new)} 条课程更新" if new else "")))
                    board["notice"] = message
                    threading.Thread(target=self._dispatch, args=(message,), daemon=True).start()
                new_data = dict(enabled=enabled, sent=sorted(due_keys if enabled else sent & due_keys),
                                updates=updates)
                if new_data != data:
                    _save(self.path, new_data)
        except (ValueError, OSError, Timeout, TypeError):
            board.update(reminders=False, reminder_warning=True)
