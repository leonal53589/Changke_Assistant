"""Codex model discovery and settings; never contact a real CLI or model."""
import json
import os
import subprocess
import unittest
from unittest.mock import patch

from homework_models import catalog, settings, validate


MODEL = {"slug": "gpt-demo", "display_name": "Demo", "visibility": "list",
         "base_instructions": "private", "default_reasoning_level": "medium",
         "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"},
                                        {"effort": "high"}, {"effort": "ultra"}]}
CHOICE = {"id": "gpt-demo", "name": "Demo", "efforts": ["low", "medium", "high", "ultra"],
          "default_effort": "medium"}


def response(data):
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(data).encode())


@patch("homework_codex._env", return_value={"PATH": "/safe"})
@patch("homework_codex._executable", return_value="/safe/codex")
@patch("homework_models.subprocess.run")
class CatalogTests(unittest.TestCase):
    def test_catalog_filters_rows_and_raw_content(self, run, exe, env):
        run.return_value = response({"models": [
            None, {}, dict(MODEL, visibility="hide", slug="private"),
            dict(MODEL, slug="--invalid"), MODEL, MODEL,
        ]})
        self.assertEqual(catalog(), ([CHOICE], ""))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["/safe/codex", "debug", "models"])
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["env"], {"PATH": "/safe"})
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertGreater(kwargs["timeout"], 0)

    def test_accepts_list_and_malformed_levels(self, run, exe, env):
        run.return_value = response([dict(MODEL, display_name=None, default_reasoning_level="mid",
                                          supported_reasoning_levels=["mid", "medium", {}, [], "unknown", "max"])])
        self.assertEqual(catalog(), ([dict(CHOICE, name="gpt-demo", efforts=["medium", "max"])], ""))

    def test_falls_back_to_bundled_catalog(self, run, exe, env):
        for error in (subprocess.TimeoutExpired("private", 8),
                      subprocess.CalledProcessError(1, "private"),
                      response({"private": True}), response([])):
            with self.subTest(error=error):
                run.side_effect = [error, response([MODEL])]
                models, note = catalog()
                self.assertEqual(models, [CHOICE])
                self.assertIn("内置", note)
                self.assertNotIn("private", note)
                self.assertEqual(run.call_args.args[0][-1], "--bundled")

    def test_unavailable_catalog_and_executable_do_not_leak_errors(self, run, exe, env):
        run.side_effect = OSError("private")
        self.assertEqual(catalog()[0], [])
        self.assertEqual(run.call_count, 2)
        exe.side_effect = RuntimeError("private")
        models, note = catalog()
        self.assertFalse(models)
        self.assertNotIn("private", note)
        self.assertIn("默认", note)


class SettingsTests(unittest.TestCase):
    @patch.dict(os.environ, {"CHANGKE_CODEX_MODEL": "gpt-demo", "CHANGKE_CODEX_EFFORT": "mid"}, clear=True)
    @patch("homework_models.subprocess.run")
    def test_settings_inherit_or_explicitly_clear_environment(self, run):
        self.assertEqual(settings({}), ("gpt-demo", "medium"))
        self.assertEqual(settings({"codex_effort": ""}), ("gpt-demo", ""))
        self.assertEqual(settings({"codex_model": "", "codex_effort": ""}), ("", ""))
        self.assertEqual(settings({"codex_model": "other/demo-2.1", "codex_effort": "xhigh"}),
                         ("other/demo-2.1", "xhigh"))
        run.assert_not_called()

    def test_invalid_options(self):
        for model in [True, 5, None, "--arg", "bad name", "bad\n", "key=1", "x/../y", "x" * 129]:
            with self.subTest(model=model), self.assertRaises(ValueError):
                validate(model, "")
        for effort in [None, ["high"], "bad", "low -c", " high"]:
            with self.subTest(effort=effort), self.assertRaises(ValueError):
                validate("gpt-demo", effort)
        with self.assertRaises(ValueError):
            validate("", "low")

    def test_catalog_membership_required_only_when_provided(self):
        self.assertEqual(validate("", "", []), ("", ""))
        self.assertEqual(validate("gpt-demo", "max"), ("gpt-demo", "max"))
        self.assertEqual(validate("gpt-demo", "mid", [CHOICE]), ("gpt-demo", "medium"))
        self.assertEqual(validate("gpt-demo", "", [CHOICE]), ("gpt-demo", ""))
        for model, effort, catalog_data in [("gpt-demo", "max", [CHOICE]), ("other", "", [CHOICE]),
                                            ("gpt-demo", "medium", [])]:
            with self.subTest(model=model, effort=effort), self.assertRaises(ValueError):
                validate(model, effort, catalog_data)
