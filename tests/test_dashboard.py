"""Offline scheduling and desktop checks. All exports, ledgers and downloads are temporary."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import dashboard
from dashboard import CST, Reminders, calendar_bytes, classify, enrich, parse_due
from gui_bridge import JSApi
from tronclass_client import Course, DownloadableFile


NOW = datetime(2026, 12, 20, 8, tzinfo=CST)


def task(hours=48, **changes):
    return dict({"id": "8-private-id", "kind": "homework", "status": "ready",
                 "title": "实验", "course": "课程", "description": "private-body",
                 "due_at": (NOW + timedelta(hours=hours)).isoformat()}, **changes)


class ScheduleTests(unittest.TestCase):
    def test_dates_are_local_even_across_midnight(self):
        self.assertEqual(parse_due("2026-12-20T16:10:00Z"), datetime(2026, 12, 21, 0, 10, tzinfo=CST))
        self.assertEqual(parse_due("2026-12-20 08:00"), NOW)
        for invalid in (None, "", "unknown", 42, "2026-02-29"):
            self.assertIsNone(parse_due(invalid))

    def test_planning_hints(self):
        plan = classify(task(description="小组用指定模板，交纸质报告，答辩前上传 report.ZIP"))
        self.assertTrue({"线下交付", "小组协作", "答辩演示", "指定模板", "需打包"} <= set(plan["tags"]))
        self.assertIn("测验", classify(task(kind="quiz"))["tags"])
        self.assertTrue(classify(task(title="选做练习"))["optional"])
        self.assertTrue(classify(task(message="本次无需提交"))["optional"])

    def test_same_day_counts_and_seven_day_boundary(self):
        rows = [task(), task(49), task(title="选做"), task(status="submitted"),
                task(platform_status="submitted"), task(status="inactive"), task(0),
                task(7 * 24 + 1), task(8 * 24), task(due_at=None)]
        enrich(rows, NOW)
        plans = [row["plan"] for row in rows]
        self.assertEqual(plans[0]["same_day"], 2)
        self.assertEqual((plans[0]["day"], plans[0]["time"]), ("2026-12-22", "08:00"))
        self.assertTrue(plans[6]["overdue"])
        self.assertTrue(plans[7]["upcoming"])
        self.assertFalse(plans[8]["upcoming"])
        self.assertIsNone(plans[9]["days"])
        self.assertFalse(plans[9]["overdue"])

    def test_calendar_escapes_content_and_folds_utf8_lines(self):
        title = "实验🧪" * 18 + ",;\\\r\nBEGIN:VALARM"
        data, count = calendar_bytes([task(96, title=title, updated_at="2026-12-19T11:00Z")],
                                     "private-account", NOW)
        self.assertEqual(count, 1)
        self.assertTrue(data.endswith(b"END:VCALENDAR\r\n"))
        for line in data.split(b"\r\n"):
            self.assertLessEqual(len(line), 75)
            line.decode("utf-8")
        text = data.replace(b"\r\n ", b"").decode()
        self.assertIn(r"\,\;\\", text)
        self.assertIn("实验🧪" * 18, text)
        self.assertNotIn("private-", text)
        self.assertEqual(text.splitlines().count("BEGIN:VALARM"), 2)
        self.assertIn("DTSTART:20261224T000000Z", text)
        self.assertIn("LAST-MODIFIED:20261219T110000Z", text)

    def test_calendar_filters_and_future_alarms_only(self):
        excluded = [task(0), task(-1), task(title="选做"), task(due_at="invalid"),
                    task(status="submitted"), task(platform_status="submitted"), task(status="inactive")]
        with self.assertRaises(ValueError):
            calendar_bytes(excluded, 1, NOW)
        for hours, triggers in ((24, []), (72, [24]), (73, [72, 24])):
            data, count = calendar_bytes(excluded + [task(hours)], 1, NOW)
            self.assertEqual(count, 1)
            self.assertEqual([line for line in data.decode().splitlines() if line.startswith("TRIGGER:")],
                             [f"TRIGGER:-PT{h}H" for h in triggers])

    def test_uid_survives_rescheduling_but_is_scoped_to_account(self):
        def uid(account, hours):
            content, _ = calendar_bytes([task(hours)], account, NOW)
            return next(line for line in content.splitlines() if line.startswith(b"UID:"))
        self.assertEqual(uid(1, 30), uid(1, 48))
        self.assertNotEqual(uid(1, 30), uid(2, 30))

    def test_diagnostics_uses_an_allowlist_and_handles_missing_packages(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "private-key"}), patch(
                "dashboard.metadata.version", side_effect=dashboard.metadata.PackageNotFoundError):
            text = dashboard.diagnostics()
        self.assertNotIn("private-key", text)
        report = json.loads(text)
        self.assertEqual(set(report), {"application", "platform", "architecture", "python", "packaged", "dependencies"})
        self.assertEqual(report["dependencies"]["pywebview"], "unknown")


class TemporaryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def mock(self, target, **kwargs):
        context = patch(target, **kwargs)
        self.addCleanup(context.stop)
        return context.start()


class ReminderTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.reminders = Reminders(self.root)
        self.notify = self.mock("dashboard._notify")
        # Run the dispatch synchronously so failures are observable without sleeping.
        thread = self.mock("dashboard.threading.Thread")
        thread.return_value.start.side_effect = lambda: thread.call_args.kwargs["target"](
            *thread.call_args.kwargs["args"])

    def check(self, *tasks, now=NOW, updates=(), **changes):
        board = dict({"tasks": tasks, "updates": [{"id": i} for i in updates],
                      "last_sync": NOW.isoformat()}, **changes)
        enrich(tasks, now)
        self.reminders.check(board, now)
        return board

    def test_opt_in_and_skip_unsynced_boards(self):
        self.assertFalse(self.check(task())["reminders"])
        with self.assertRaises(ValueError):
            self.reminders.enable("true")
        self.reminders.enable(True)
        for changes in ({"busy": True}, {"error": "offline"}, {"last_sync": None}):
            self.check(task(), **changes)
        self.check(task(0), task(73), task(status="submitted"), task(title="选做"))
        self.notify.assert_not_called()
        self.assertTrue(self.check(task())["reminders"])
        self.notify.assert_called_once()
        self.reminders.enable(False)
        self.check(task(10))
        self.notify.assert_called_once()

    def test_tiers_survive_restart_and_deadline_changes(self):
        self.reminders.enable(True)
        self.check(task(72))
        self.reminders = Reminders(self.root)
        self.check(task(72))
        self.notify.assert_called_once()
        self.check(task(72), now=NOW + timedelta(hours=48))
        self.check(task(72), now=NOW + timedelta(hours=49))
        self.assertEqual(self.notify.call_count, 2)
        self.check(task(70), now=NOW + timedelta(hours=49))
        self.assertEqual(self.notify.call_count, 3)
        self.assertNotIn("private-id", self.reminders.path.read_text(encoding="utf-8"))

    def test_old_updates_become_baseline_and_notifications_are_generic(self):
        self.reminders.enable(True)
        self.check(updates=(1,))
        self.notify.assert_not_called()
        row = task(course="private-course", title="private-title")
        board = self.check(row, updates=(2, 1))
        self.assertEqual(board["notice"], "1 项任务即将截止，1 条课程更新")
        self.check(row, updates=(2, 1))
        self.notify.assert_called_once_with(board["notice"])

    def test_notification_error_is_surfaced_on_next_poll(self):
        self.reminders.enable(True)
        self.notify.side_effect = OSError("offline")
        self.check(task())
        self.assertTrue(self.check(task())["reminder_warning"])

    def test_corrupt_ledger_is_reset_with_notifications_off(self):
        for bad in ("{", "null", "[]", '{"enabled":"false"}',
                    '{"enabled":true,"sent":[{}]}', '{"enabled":true,"updates":null}'):
            with self.subTest(ledger=bad):
                self.reminders.path.write_text(bad, encoding="utf-8")
                self.assertFalse(self.check(task())["reminders"])
                self.assertFalse(json.loads(self.reminders.path.read_text(encoding="utf-8"))["enabled"])
        self.notify.assert_not_called()


class NotificationTests(unittest.TestCase):
    @patch("dashboard.subprocess.run")
    def test_commands_are_invoked_without_shell(self, run):
        message = "1 项任务即将截止"
        with patch("dashboard.sys.platform", "linux"), patch("dashboard.shutil.which", return_value="notify-send"):
            dashboard._notify(message)
            self.assertEqual(run.call_args.args[0][-1], message)
            self.assertFalse(run.call_args.kwargs.get("shell"))
        with patch("dashboard.sys.platform", "win32"), patch.dict(os.environ, {"GEMINI_API_KEY": "secret"}), patch(
                "dashboard.subprocess.CREATE_NO_WINDOW", 1, create=True):
            dashboard._notify(message)
            self.assertNotIn(message, " ".join(run.call_args.args[0]))
            self.assertEqual(run.call_args.kwargs["env"]["CHANGKE_NOTICE"], message)
            self.assertNotIn("GEMINI_API_KEY", run.call_args.kwargs["env"])
            self.assertFalse(run.call_args.kwargs.get("shell"))


class BridgeTests(TemporaryTest):
    def setUp(self):
        super().setUp()
        self.auth = self.root / ".auth_state.json"
        self.mock("gui_bridge.AUTH_STATE_FILE", new=self.auth)
        self.mock("gui_bridge.DEFAULT_DOWNLOAD_DIR", new=self.root)
        self.mock("requests.Session.send", side_effect=AssertionError("unexpected network"))
        self.mock("dashboard._notify")
        self.api = JSApi()
        self.api._account = 1
        self.api._session = self.session = MagicMock()
        self.api._client = self.client = MagicMock()
        self.api._homework = self.service = MagicMock()
        self.service.state.return_value = {"busy": False, "tasks": [task()]}
        self.api._reminders = Reminders(self.root)
        self.api._window = MagicMock()
        self.dialog = self.api._window.create_file_dialog
        self.events = []
        self.api.emit_event = self.events.append
        self.api.cached_courses = [Course(8, "课程", semester="第一学期")]
        self.url = "https://media2.szu.edu.cn/doc?signature=private-url"
        self.note = DownloadableFile("1", "课件.txt", self.url, category="courseware",
                                     extra_meta={"owner": "private-user"}, course_id=8)
        self.file = DownloadableFile("2", "作业.txt", self.url, 4, "作业", "homework", course_id=8)
        self.locked = DownloadableFile("3", "只读.txt", "", allowed=False, course_id=8)
        self.client.get_courseware_files.return_value = [self.note, self.note, self.locked]
        self.client.get_homework_files.return_value = [self.file]

    def preview(self, scope="all"):
        return self.api.preview_download([8], str(self.root), scope)

    def test_preview_exposes_only_public_fields_without_fetching_links(self):
        result = self.preview("courseware")
        self.assertEqual([row["status"] for row in result["items"]], ["new", "restricted"])
        self.assertEqual(result["items"][0]["semester"], "第一学期")
        self.assertNotIn("private-", json.dumps(result))
        self.client.get_homework_files.assert_not_called()
        self.session.get.assert_not_called()
        self.assertIn("error", self.api.start_download([result["items"][1]["token"]]))

    def test_bad_or_expired_token_rejects_entire_batch(self):
        old = self.preview()["items"][0]["token"]
        token = self.preview("homework")["items"][0]["token"]
        for selection in ([], None, token, [123], [old], [token, "unknown"]):
            with self.subTest(selection=selection):
                self.assertIn("error", self.api.start_download(selection))
        self.assertIsNone(self.api._download_thread)
        self.session.get.assert_not_called()

    def test_only_selected_files_are_transferred_once_and_reindexed(self):
        response = self.session.get.return_value
        response.status_code = 200
        response.headers = {"Content-Length": "4"}
        response.iter_content.return_value = [b"data"]
        rows = self.preview()["items"]
        selected = next(row["token"] for row in rows if row["file_name"] == "作业.txt")
        self.assertTrue(self.api.start_download([selected, selected])["success"])
        self.api._download_thread.join(timeout=5)
        self.assertFalse(self.api._download_thread.is_alive())
        self.assertEqual(self.events[-1]["downloaded"], 1)
        self.assertNotIn("private-", json.dumps(self.events))
        self.client.get_homework_files.assert_called_once_with(8)
        self.client.get_courseware_files.assert_called_once_with(8)
        self.session.get.assert_called_once()
        self.assertEqual([p.read_bytes() for p in self.root.rglob("*.txt")], [b"data"])
        self.assertIn("error", self.api.start_download([selected]))
        self.assertEqual(self.preview("homework")["items"][0]["status"], "downloaded")

    def test_unknown_courses_scope_and_directory_are_rejected_before_scan(self):
        self.api.cached_courses.append(Course(1, "另一门课程"))
        for ids in ([8, 9], [], None, [True], ["8"], [{}]):
            self.assertIn("error", self.api.preview_download(ids, str(self.root), "all"))
        for folder in (None, "", str(self.root / "other")):
            self.assertIn("error", self.api.preview_download([8], folder, "all"))
        self.assertIn("error", self.preview("*"))
        self.client.get_courseware_files.assert_not_called()
        self.client.get_homework_files.assert_not_called()
        self.dialog.return_value = [str(self.root / "chosen")]
        self.assertEqual(len(self.api.preview_download([8], self.api.choose_directory(), "homework")["items"]), 1)

    def test_partial_scan_failure_is_visible_and_redacted(self):
        self.client.get_courseware_files.side_effect = OSError("private-url")
        result = self.preview()
        self.assertEqual(len(result["errors"]), 1)
        self.assertNotIn("private-url", json.dumps(result))
        self.assertEqual([row["file_name"] for row in result["items"]], ["作业.txt"])

    def test_cancel_scan_invalidates_partial_selection(self):
        def cancel(_):
            self.api.cancel_download()
            return [self.note]

        self.client.get_courseware_files.side_effect = cancel
        self.assertTrue(self.preview()["cancelled"])
        self.assertFalse(self.api._preview)
        self.client.get_homework_files.assert_not_called()
        self.client.get_courseware_files.side_effect = None
        self.client.get_homework_files.side_effect = cancel
        self.assertTrue(self.preview()["cancelled"])
        self.assertFalse(self.api._preview)

    def test_logout_does_not_report_success_if_credentials_cannot_be_removed(self):
        self.auth.mkdir()
        self.assertIn("error", self.api.logout())
        self.session.close.assert_not_called()

    def test_logout_refuses_busy_then_revokes_sessions_and_tokens(self):
        self.auth.write_text("{}", encoding="utf-8")
        token = self.preview()["items"][0]["token"]
        self.service.state.return_value["busy"] = True
        self.assertIn("error", self.api.logout())
        self.assertTrue(self.auth.is_file())
        self.service.state.return_value["busy"] = False
        self.assertTrue(self.api.logout()["success"])
        self.assertFalse(self.auth.exists())
        self.session.cookies.clear.assert_called_once()
        self.session.close.assert_called_once()
        self.service.close.assert_called_once()
        self.assertEqual(self.api.get_courses(), [])
        self.assertIn("error", self.api.start_download([token]))
        self.assertIn("error", self.preview())
        self.assertFalse(self.api.set_reminders(True))
        self.assertIn("error", self.api.export_calendar())
        with self.assertRaises(PermissionError):
            self.api.homework_state()

    def test_account_switch_resets_selection_and_remember_is_explicit(self):
        token = self.preview()["items"][0]["token"]
        authenticate = self.mock("gui_bridge.get_authenticated_session")
        self.mock("gui_bridge.TronClassClient").return_value.get_current_user.return_value = {"id": 2}
        workflow = self.mock("gui_bridge.HomeworkService").return_value.workflow
        workflow.root, workflow.account = self.root, 2
        self.assertTrue(self.api.login(False)["success"])
        authenticate.assert_called_once_with(force_relogin=True, auth_file=None)
        self.assertIn("error", self.api.start_download([token]))
        self.assertEqual(self.api.cached_courses, [])
        self.service.close.assert_called_once()
        self.session.close.assert_called_once()

    def test_state_and_native_save_dialog_cancellation_extensions_and_overwrite(self):
        self.mock("gui_bridge.datetime", wraps=datetime).now.return_value = NOW
        self.mock("dashboard.datetime", wraps=datetime).now.return_value = NOW
        self.assertTrue(self.api.set_reminders(True))
        state = self.api.homework_state()
        self.assertEqual(state["today"], "2026-12-20")
        self.assertEqual(state["tasks"][0]["plan"]["days"], 2)
        self.assertTrue(state["reminders"])
        self.dialog.return_value = None
        self.assertEqual(self.api.export_calendar()["count"], 0)
        self.dialog.return_value = [str(self.root / "calendar")]
        self.assertEqual(self.api.export_calendar()["count"], 1)
        target = self.root / "calendar.ics"
        self.assertIn(b"BEGIN:VCALENDAR", target.read_bytes())
        target.write_bytes(b"original")
        self.assertIn("error", self.api.export_calendar())
        self.assertEqual(target.read_bytes(), b"original")
        self.dialog.return_value = str(self.root / "report.json")
        self.assertTrue(self.api.export_diagnostics())
        report = (self.root / "report.json").read_text(encoding="utf-8")
        self.assertIn("dependencies", json.loads(report))
        self.assertNotIn("private-", report)

    @patch("gui_bridge.webbrowser.open", return_value=True)
    def test_open_only_known_courses(self, browser):
        for invalid in (99, False, "../", "8"):
            self.assertFalse(self.api.open_course(invalid))
        browser.assert_not_called()
        self.assertTrue(self.api.open_course(8))
        self.assertTrue(browser.call_args.args[0].endswith("/course/8/homework#/"))
