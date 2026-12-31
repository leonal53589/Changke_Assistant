"""Only local temporary files and synthetic GitHub responses."""
import io
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

import requests

import homework_skill_sources as sources


REPO = "https://github.com/student/report-skills"
SKILL = "---\nname: '写实验报告'\ndescription: 示例\n---\n# 例子\n\n结合实测数据。"
REF = "references/acceptance-checklist.md"


def package(items):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        for path, text in items:
            archive.writestr(path, text)
    return data.getvalue()


def response(data, status=200, **headers):
    result = requests.Response()
    result.status_code = status
    result.raw = io.BytesIO(data)
    result.headers.update(headers)
    return result


class LocalSkill(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / "SKILL.md"
        self.file.write_bytes(SKILL.replace("\n", "\r\n").encode("utf-8-sig"))
        self.archive = self.root / "report.zip"
        self.refs = self.root / "references"
        self.refs.mkdir()
        (self.root / REF).write_text("检查数据。", encoding="utf-8")

    def test_file_only_no_adjacent_files_or_absolute_path(self):
        self.assertEqual(sources.local(self.file),
                         {"name": "写实验报告", "source": "SKILL.md", "text": SKILL})
        text = self.root / "instructions.txt"
        text.write_text("确保数据来源真实", encoding="utf-8")
        self.assertEqual(sources.local(text)["name"], "instructions")
        text.write_text("# " + "字" * 81, encoding="utf-8")
        self.assertEqual(len(sources.local(text)["name"]), 80)

    def test_folder_and_zip_same_text_and_references_only(self):
        (self.refs / "b.txt").write_text("标题", encoding="utf-8")
        (self.refs / "ignored.py").write_bytes(b"\xff")
        (self.refs / "other").mkdir()
        (self.refs / "other" / "skip.md").write_bytes(b"\xff")
        folder = sources.local(self.root)
        self.assertEqual(folder["source"], self.root.name)
        self.assertEqual(folder["text"], SKILL + "\n\n## " + REF + "\n\n检查数据。\n\n## references/b.txt\n\n标题")
        self.archive.write_bytes(package([("demo/SKILL.md", SKILL), ("demo/references/b.txt", "标题"),
                                          ("demo/" + REF, "检查数据。"), ("scripts/test.py", b"\xff"),
                                          ("demo/.env", b"\xff"), ("demo/references/other/skip.md", b"\xff")]))
        self.assertEqual(sources.local(self.archive), dict(folder, source="report.zip"))

    def test_invalid_text_and_limits(self):
        for data in [b"", b"\xfa", b"abc\x00", b"api_key=fake-only", b"x" * 40_001]:
            with self.subTest(count=len(data)), self.assertRaises(ValueError):
                self.file.write_bytes(data)
                sources.local(self.file)
        self.file.write_bytes(b"x" * 40_000)
        self.assertEqual(len(sources.local(self.file)["text"]), 40_000)
        with self.assertRaisesRegex(ValueError, "40000"):
            sources.local(self.root)
        with patch.object(sources, "_MAX_REFERENCES", 0), self.assertRaisesRegex(ValueError, "参考资料"):
            sources.local(self.root)

    def test_reject_sensitive_names_and_links(self):
        with self.assertRaises(ValueError):
            sources.local(self.refs / "credentials.md")
        alias = self.root / "alias.md"
        try:
            alias.symlink_to(self.file)
        except OSError:
            self.skipTest("当前系统不支持创建符号链接")
        with self.assertRaises(ValueError):
            sources.local(alias)
        linked = self.root / "demo"
        linked.mkdir()
        (linked / "SKILL.md").write_text("demo")
        (linked / "references").symlink_to(self.refs, target_is_directory=True)
        with self.assertRaises(ValueError):
            sources.local(linked)

    def test_bad_local_input_does_not_disclose_paths(self):
        for path in [Path("relative.md"), self.refs, self.root / "absent.txt",
                     self.root / "go" / ".." / "SKILL.md", self.root / "device:stream.txt"]:
            with self.subTest(path=path), self.assertRaises(ValueError) as exc:
                sources.local(path)
            self.assertNotIn(str(self.root), str(exc.exception))
        with patch("homework_workspace.read_regular", side_effect=PermissionError(str(self.file))), \
                self.assertRaises(ValueError) as exc:
            sources.local(self.file)
        self.assertNotIn(str(self.file), str(exc.exception))

    def test_invalid_zip_paths_duplicates_and_limits(self):
        link = ZipInfo("references/link.txt")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        # Windows normalizes backslashes on write. Set the wire name after ZipInfo
        # construction so the reader actually encounters the malformed separator.
        backslash = ZipInfo("x/y")
        backslash.filename = "x\\y"
        for member in ["../x", "/absolute", "C:/drive", backslash, "a//b", "skill.MD", link, "references/token.txt"]:
            data = package([("SKILL.md", SKILL), (member, "evil")])
            if member is backslash:
                self.assertEqual(data.count(b"x\\y"), 2)  # local header and central directory
            self.archive.write_bytes(data)
            with self.subTest(member=member), self.assertRaises(ValueError):
                sources.local(self.archive)
        self.archive.write_bytes(package([("SKILL.md", SKILL)]))
        for limit in ["_MAX_EXPANDED", "_MAX_FILE", "_MAX_ARCHIVE", "_MAX_ENTRIES"]:
            with self.subTest(limit=limit), patch.object(sources, limit, 0), self.assertRaises(ValueError):
                sources.local(self.archive)
        self.archive.write_bytes(b"damaged")
        with self.assertRaisesRegex(ValueError, "压缩包"):
            sources.local(self.archive)


class GitHubSkill(unittest.TestCase):
    def setUp(self):
        send = patch("requests.Session.send")
        self.send = send.start()
        self.addCleanup(send.stop)
        netrc = patch("requests.sessions.get_netrc_auth", side_effect=AssertionError("netrc must stay unused"))
        netrc.start()
        self.addCleanup(netrc.stop)

    def test_default_branch_public_download_with_no_credentials(self):
        data = package([("report-HEAD/", ""), ("report-HEAD/lib/SKILL.md", SKILL),
                        ("report-HEAD/lib/" + REF, "check"), ("report-HEAD/.gitignore", "*")])
        self.send.return_value = response(data, **{"Content-Length": str(len(data))})
        skill = sources.github(REPO + ".git/")
        self.assertEqual(skill, {"name": "写实验报告", "text": SKILL + "\n\n## " + REF + "\n\ncheck", "source": REPO})
        self.send.assert_called_once()
        req, = self.send.call_args.args
        self.assertEqual(req.url, "https://codeload.github.com/student/report-skills/zip/HEAD")
        self.assertEqual(req.headers["Accept-Encoding"], "identity")
        self.assertNotIn("Cookie", req.headers)
        self.assertNotIn("Authorization", req.headers)
        kwargs = self.send.call_args.kwargs
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(kwargs["stream"])
        self.assertTrue(kwargs["timeout"])

    def test_ambiguous_and_explicit_subfolder_or_file(self):
        data = package([("report-v1/one/SKILL.md", "first"), ("report-v1/two/SKILL.md", "second"),
                        ("report-v1/one/" + REF, "private"), ("report-v1/plain text.txt", "third")])
        self.send.side_effect = [response(data) for _ in range(4)]
        with self.assertRaisesRegex(ValueError, "多个 Skill"):
            sources.github(REPO)
        url = REPO + "/tree/v1/two"
        self.assertEqual(sources.github(url), {"name": "SKILL", "source": url, "text": "second"})
        self.assertTrue(self.send.call_args.args[0].url.endswith("/zip/v1"))
        self.assertEqual(sources.github(REPO + "/blob/v1/plain%20text.txt")["text"], "third")
        with self.assertRaises(ValueError):
            sources.github(REPO + "/tree/v1/unknown")

    def test_raw_link_only_fetches_codeload_and_canonicalizes_source(self):
        data = package([("report-main/课例/SKILL.md", SKILL), ("report-main/课例/" + REF, "test")])
        self.send.return_value = response(data)
        result = sources.github("https://raw.githubusercontent.com/student/report-skills/refs/heads/main/课例/SKILL.md")
        self.assertEqual(result["source"], REPO + "/blob/main/%E8%AF%BE%E4%BE%8B/SKILL.md")
        self.assertIn("checklist", result["text"])
        self.assertEqual(self.send.call_args.args[0].url,
                         "https://codeload.github.com/student/report-skills/zip/main")

    def test_invalid_links_do_not_trigger_network(self):
        for url in ["http://github.com/o/r", "https://github.com.evil.com/o/r", "https://github.com@wrong/o/r",
                    "https://account@github.com/o/r", "https://github.com:443/o/r", REPO + "?key=abc",
                    REPO + "/tree/main/%2E%2E", REPO + "/blob/tag/%ff.md", REPO + "/tree/foo%2fbar",
                    REPO + "/tree/main/%252e%252e", REPO + "/blob/main/file.sh", REPO + "/tree/../skill",
                    REPO + "/tree/main/\ud800", REPO + "/blob/main/secrets.md",
                    "https://raw.githubusercontent.com.invalid/student/report-skills/main/SKILL.md"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                sources.github(url)
        self.send.assert_not_called()

    def test_reject_redirects_incomplete_oversize_encoding_and_redact_network_errors(self):
        secret = "https://example.invalid/?sensitive"
        self.send.side_effect = [response(b"", 302, Location=secret), response(b"", 404),
                                 response(b"", **{"Content-Length": "12"}), response(b"12345"),
                                 response(b"", **{"Content-Encoding": "gzip"}),
                                 response(b"ab", **{"Content-Length": "3"}), requests.ConnectionError(secret)]
        with patch.object(sources, "_MAX_ARCHIVE", 4):
            for i in range(7):
                with self.subTest(i=i), self.assertRaises(ValueError) as exc:
                    sources.github(REPO)
                self.assertNotIn("sensitive", str(exc.exception))
        self.assertEqual(self.send.call_count, 7)
