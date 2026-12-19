"""Exercise the real desktop RPC and background worker without opening any sockets."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch

import requests

from auth import create_base_session
from config import BASE_URL
from gui_bridge import JSApi
from homework_service import HomeworkService


class DesktopFlow(unittest.TestCase):
    def setUp(self):
        gemini = patch("homework_service.homework_gemini.detect", return_value=(False, "offline"))
        gemini.start()
        self.addCleanup(gemini.stop)
        detection = patch("homework_service.homework_codex.detect", return_value=(False, "offline"))
        detection.start()
        self.addCleanup(detection.stop)
        self.data = tempfile.TemporaryDirectory()
        self.addCleanup(self.data.cleanup)
        self.directory = Path(self.data.name)
        self.writes = []
        self.fake = create_base_session()
        self.fake.trust_env = False
        self.fake.headers["X-SESSION-ID"] = "offline-session"
        self.addCleanup(self.fake.close)

    def respond(self, request, **kwargs):
        method = request.method
        url = urlsplit(request.url)
        path = url.path
        if method != "GET" and url.hostname != "localhost":
            self.writes.append((method, path))
        if url.hostname == "localhost":
            self.assertNotIn("X-SESSION-ID", request.headers)
            output = {"complete": True, "checks": ["请核对结果"],
                      "files": [{"name": "report.pdf", "content": "结果分析"}]}
            payload = {"choices": [{"message": {"content": json.dumps(output)}}]}
        elif url.hostname == "media2.szu.edu.cn":
            self.assertNotIn("X-SESSION-ID", request.headers)
            self.assertEqual(method, "PUT")
            self.assertIn(b"%PDF-", request.body)
            payload = {}
        else:
            self.assertTrue(request.url.startswith(BASE_URL + "/"))
            self.assertEqual(request.headers.get("X-SESSION-ID"), "offline-session")
            todo = {"course_name": "本地演示课", "id": 55, "course_id": 12, "title": "演示作业",
                    "type": "homework", "is_locked": False, "is_student": True}
            if path == "/api/profile":
                payload = {"id": 30, "name": "模拟账号"}
            elif path == "/api/users/30/courses":
                payload = {"courses": [{"id": 12, "name": todo["course_name"]}]}
            elif path == "/api/todos":
                payload = {"todo_list": [todo]}
            elif path == "/api/activities/55":
                payload = {**todo, "published": True, "is_closed": False, "is_in_progress": True,
                           "user_submit_count": 0, "is_started": True, "submit_by_group": False,
                           "data": {"description": "提交格式为 PDF", "homework_type": "file_upload", "mode": "normal"}}
            elif path == "/api/course/12/coursewares":
                payload = {"activities": []}
            elif path == "/api/activities/55/students/30/submission_list":
                payload = {"list": [{"id": 91, "is_draft": False, "submitted_at": "2026-12-01T01:00:00Z",
                                     "uploads": [{"id": 6}]}] if len(self.writes) == 3 else []}
            elif path == "/api/uploads":
                self.assertEqual(json.loads(request.body)["name"], "report.pdf")
                payload = {"id": 6, "upload_url": "https://media2.szu.edu.cn/mock"}
            elif path == "/api/course/activities/55/submissions":
                self.assertEqual(json.loads(request.body)["uploads"], [6])
                payload = {}
            else:
                raise AssertionError("unexpected mock path " + path)
        r = requests.Response()
        r.status_code = 200
        r.headers["Content-Type"] = "application/json"
        r._content = json.dumps(payload).encode()
        return r

    def wait_for(self, bridge, status):
        limit = time.monotonic() + 5
        while time.monotonic() < limit:
            state = bridge.homework_state()
            if not state["busy"]:
                self.assertFalse(state["error"], state["error"])
                if state["tasks"] and state["tasks"][0]["status"] == status:
                    return state["tasks"][0]
            time.sleep(.01)
        self.fail(f"expected {status}, found {state}")

    def check_desktop(self, live):
        def service(session, account, **kwargs):
            return HomeworkService(session, account, directory=self.directory, **kwargs)

        env = {"CHANGKE_AI_BASE_URL": "http://localhost:8010/v1", "CHANGKE_AI_MODEL": "mock"}
        with (patch.dict(os.environ, env, clear=True),
              patch("gui_bridge.load_session_from_file", return_value=self.fake),
              patch("gui_bridge.HomeworkService", side_effect=service),
              patch.object(requests.Session, "send", side_effect=self.respond)):
            bridge = JSApi(live=live)
            initial = bridge.get_initial_state()
            self.addCleanup(bridge._homework.close)
            self.assertEqual(initial["user_name"], "模拟账号")
            self.assertEqual(len(initial["courses"]), 1)
            self.wait_for(bridge, "ready")
            self.assertFalse(bridge.homework_state()["auto_generate"])
            generation = "auto_generate_on" if live else "prepare"
            self.assertTrue(bridge.homework_action(generation, "", "", "")["success"])
            task = self.wait_for(bridge, "generated")
            self.assertEqual(bridge.homework_state()["auto_generate"], live)
            self.assertEqual(self.writes, [])
            self.assertIn("结果分析", task["preview"])
            self.assertNotIn("approved_at", task)
            self.assertFalse(bridge.homework_action("approve", task["id"], task["version"], "")["success"])
            self.assertFalse(bridge.homework_action("submit", task["id"], "stale", "")["success"])
            self.assertEqual(self.writes, [])
            sent = bridge.homework_action("submit", task["id"], task["version"], "")
            self.assertEqual(sent["success"], live)
            if live:
                result = self.wait_for(bridge, "submitted")
                self.assertEqual(result["receipt"], "91")
                self.assertFalse(bridge.homework_action("submit", task["id"], task["version"], "")["success"])
            else:
                self.assertIn("未启用提交", sent["error"])
                self.assertEqual(self.wait_for(bridge, "generated"), task)
            self.assertEqual(self.writes, [
                ("POST", "/api/uploads"), ("PUT", "/mock"), ("POST", "/api/course/activities/55/submissions")
            ] if live else [])

    def test_default_generation_never_writes_to_platform(self):
        self.check_desktop(False)

    def test_explicit_student_submit_on_fully_mocked_transport(self):
        self.check_desktop(True)
