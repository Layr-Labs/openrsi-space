from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "script/check_installed.py"
SPEC = importlib.util.spec_from_file_location("check_installed", SCRIPT)
installed = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installed)


class InstalledCheckTests(unittest.TestCase):
    def test_four_commands_overlap_with_clean_environment_and_distinct_state(self):
        barrier = threading.Barrier(4)

        def check_output(args, *, env, text, cwd=None):
            barrier.wait(timeout=5)
            self.assertTrue(text)
            self.assertNotIn("PYTHONPATH", env)
            return args[1:], cwd

        with tempfile.TemporaryDirectory() as temporary, ThreadPoolExecutor(max_workers=4) as pool, \
                patch.dict(os.environ, {"PYTHONPATH": "/must/not/leak"}), \
                patch.object(installed.subprocess, "check_output", side_effect=check_output):
            root = Path(temporary)
            futures = installed.start_cli_checks(pool, "openrsi-space", root)
            self.assertEqual([future.result() for future in futures], [
                (["--help"], None),
                (["--version"], None),
                (["--state", str(root / "absent-state-status"), "journey", "status", "--json"], root),
                (["--state", str(root / "absent-state-list"), "journey", "list", "--json"], root),
            ])
            self.assertEqual(list(root.iterdir()), [])

    def test_failed_version_command_is_propagated_by_installed_check(self):
        entry_point = SimpleNamespace(group="console_scripts", name="openrsi-space")
        error = subprocess.CalledProcessError(23, ["openrsi-space", "--version"], output="version error")

        def check_output(args, **kwargs):
            if args[1:] == ["--version"]:
                raise error
            return "usage: openrsi-space harness remote"

        with patch.object(installed, "distribution", return_value=SimpleNamespace(entry_points=[entry_point])), \
                patch.object(installed.openrsi_space, "__file__", "/site-packages/openrsi_space/__init__.py"), \
                patch.object(installed.subprocess, "check_output", side_effect=check_output):
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                installed.check_installed("unused-manifest.json")
        self.assertIs(caught.exception, error)

    def test_absent_journey_state_is_checked_after_command_finishes(self):
        entry_point = SimpleNamespace(group="console_scripts", name="openrsi-space")

        def check_output(args, **kwargs):
            if args[1:] == ["--help"]:
                return "usage: openrsi-space harness remote"
            if args[1:] == ["--version"]:
                return "openrsi-space demo"
            if args[-2] == "status":
                Path(args[2]).mkdir()
                return json.dumps({"availability": "no_records", "phase": "choose", "card": "┌● Choose an idea"})
            return json.dumps({"harnesses": [], "card": "MY RESEARCH STATION"})

        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(installed, "distribution", return_value=SimpleNamespace(entry_points=[entry_point])), \
                patch.object(installed, "version", return_value="demo"), \
                patch.object(installed.openrsi_space, "__file__", "/site-packages/openrsi_space/__init__.py"), \
                patch.object(installed.subprocess, "check_output", side_effect=check_output):
            manifest = Path(temporary) / "manifest.json"
            manifest.write_text("{}")
            with self.assertRaises(AssertionError) as caught:
                try:
                    installed.check_installed(manifest)
                finally:
                    frames = traceback.extract_tb(sys.exc_info()[2])
            self.assertIn("absent-state-status", frames[-1].line, str(caught.exception))
