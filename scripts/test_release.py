"""Read only public sources and isolated fixtures. No login, GPU, installation or network."""
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import build_source as source
import release


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="public 公开 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        env = patch.dict(os.environ, CHANGKE_BUILD_DIR=str(self.root / "out"))
        env.start()
        self.addCleanup(env.stop)

    def test_source_is_reproducible_and_only_includes_named_files(self):
        with patch.object(release, "ROOT", self.root), patch.object(source, "ROOT", self.root), \
             patch.object(source, "FILES", ("README.md", "scripts/build.sh", "scripts/run.bat")):
            (self.root / "scripts").mkdir()
            for name in (*source.FILES, ".auth_state.json", "scripts/local.py"):
                (self.root / name).write_bytes(b"example\n")
            files = source.read_sources()
            self.assertEqual(set(files), set(source.FILES))
            a, b = source.build(files), source.build(files)
            self.assertNotEqual(a.parent, b.parent)
            self.assertEqual(release.sha256(a), release.sha256(b))
            with ZipFile(a) as archive:
                self.assertEqual(len(archive.namelist()), 3)
                self.assertEqual(archive.read(release.SOURCE_PREFIX + "/scripts/run.bat"), b"example\r\n")
                self.assertTrue(archive.getinfo(release.SOURCE_PREFIX + "/scripts/build.sh").external_attr >> 16 & 0o111)

    def test_unsafe_sources_rejected_without_disclosing_values(self):
        for sample in (b"sk-" + b"x" * 36, b"X-Session-ID: " + b"p" * 32,
                       b"https://example.invalid/?token=" + b"s" * 32,
                       b"/home" + b"/private/example", b"data\x00data"):
            with self.assertRaises(ValueError) as error:
                source.checked_bytes("x.txt", sample)
            self.assertNotIn(sample.decode(), str(error.exception))
        with self.assertRaises(ValueError):
            source.checked_bytes("docs/images/board.png", b"unknown image")
        file = self.root / "tracked.py"
        file.write_bytes(b"fixture")
        with patch.object(release, "ROOT", self.root):
            self.assertEqual(release.regular(file), file)
            with self.assertRaises(ValueError):
                release.regular(self.root / ".." / self.root.name / file.name)
            (self.root / "link.py").hardlink_to(file)
            with self.assertRaises(ValueError):
                release.regular(file)

    def test_collect_only_named_packages_and_reject_tampering(self):
        stage = release.stage("win")
        exe = stage / release.WINDOWS
        exe.write_bytes(b"temporary fixture")
        (stage / "unreviewed.exe").write_bytes(b"not for release")
        release.checksums([exe])
        exe.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            release.collect("windows")
        exe.write_bytes(b"temporary fixture")
        output = release.collect("windows")
        self.assertEqual({p.name for p in output.iterdir()}, {exe.name, "SHA256SUMS"})
        self.assertEqual((output / "SHA256SUMS").read_text(), f"{release.sha256(exe)}  {exe.name}\n")

    def test_version_and_ci_requirements(self):
        for filename in ("CHANGELOG.md", "dashboard.py"):
            self.assertIn(release.VERSION, (release.ROOT / filename).read_text(encoding="utf-8"))
        pins = (release.ROOT / "requirements-ci.txt").read_text(encoding="utf-8")
        for line in (release.ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
            package = re.match(r"([\w.-]+)>=", line)
            if package:
                self.assertRegex(pins, rf"(?im)^{re.escape(package[1])}==\d")
        self.assertEqual(len(source.FILES), len(set(source.FILES)))
        self.assertTrue(set(release.DESKTOP).issubset(source.FILES))


if __name__ == "__main__":
    unittest.main()
