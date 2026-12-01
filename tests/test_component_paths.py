"""Changing installed locations preserves active runs and failed selections."""
import fcntl
import importlib.util
import plistlib
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import test_runtime_updates as fixtures
runtime = fixtures.runtime
DASH = Path(__file__).resolve().parents[1] / "tools/local-dashboard"
with patch.object(sys, "path", [str(DASH), *sys.path]):
    spec = importlib.util.spec_from_file_location("component_paths_test", DASH / "component_paths.py")
    components = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(components)


class ComponentPathsTest(unittest.TestCase):
    archive = fixtures.RuntimeUpdateTest.archive
    envelope = fixtures.RuntimeUpdateTest.envelope
    sign = fixtures.RuntimeUpdateTest.sign

    def setUp(self):
        fixtures.RuntimeUpdateTest.setUp(self)
        self.editor = components.ComponentPaths(self.root, self.mac)
        self.app = self.root / "Selected.app"
        self.app.mkdir()
        self.target = self.root / "selected-vm"
        self.target.mkdir()
        for name, raw in self.files.items():
            (self.target / name).write_bytes(raw)
        (self.target / "runtime-pins.json").write_bytes((self.imported / self.release["pins"]["name"]).read_bytes())
        self.values = {"app": str(self.app), "assets": str(self.target),
                       "extractor_image": self.release["extractor"]["image"]}

    def start(self):
        with patch.object(components.jobs, "start", return_value=Mock(poll=Mock(return_value=None))):
            self.editor.start(self.values)
        self.editor.process = None

    def finish(self):
        with patch.object(components, "load_release", return_value=self.release), \
                patch.object(components, "check_app"), \
                patch.object(components, "extractor_present", return_value=True):
            components.change_paths(self.editor.directory)

    def test_saves_verified_locations_without_changing_old_runtime_or_enrollment(self):
        old_runner = (self.old_assets / "runner.json").read_bytes()
        self.start()
        self.finish()
        self.assertEqual(self.editor.status()["state"], "saved")
        config = runtime.jobs.read(self.config_file)
        self.assertEqual(config["assets"], str(self.target.resolve()))
        runner = runtime.jobs.read(self.target / "runner.json")
        self.assertEqual(runner["app"], str(self.app.resolve()))
        self.assertEqual(runner["extractor_image"], self.values["extractor_image"])
        self.assertEqual(runner["enrollment"], self.runner["enrollment"])
        self.assertEqual(config["state"], self.config["state"])
        self.assertEqual((self.old_assets / "runner.json").read_bytes(), old_runner)

    def test_invalid_component_keeps_configuration(self):
        original = self.config_file.read_bytes()
        self.values["extractor_image"] = "sha256:" + "0" * 64
        self.start()
        self.finish()
        self.assertEqual(self.editor.status()["state"], "failed")
        self.assertEqual(self.config_file.read_bytes(), original)
        self.assertFalse((self.target / "runner.json").exists())

    def test_host_lock_prevents_changes(self):
        original = self.config_file.read_bytes()
        self.start()
        with open(self.state / ".active-run.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.finish()
        self.assertIn("active", self.editor.status()["error"])
        self.assertEqual(self.config_file.read_bytes(), original)

    def test_configuration_changed_during_validation_is_preserved(self):
        self.start()
        changed = {**self.config, "source": "/new/publisher"}
        runtime.jobs.write(self.config_file, changed)
        self.finish()
        self.assertEqual(self.editor.status()["state"], "failed")
        self.assertEqual(runtime.jobs.read(self.config_file), changed)

    def test_other_folder_settings_are_not_overwritten(self):
        runtime.jobs.write(self.target / "runner.json", {"app": "/other.app"})
        self.start()
        self.finish()
        self.assertIn("different app settings", self.editor.status()["error"])
        self.assertEqual(runtime.jobs.read(self.target / "runner.json"), {"app": "/other.app"})

    def test_invalid_input_and_active_runs_do_not_start_worker(self):
        with patch.object(components.jobs, "start") as start:
            with self.assertRaises(ValueError):
                self.editor.start({**self.values, "app": "relative.app"})
            with self.assertRaises(ValueError):
                self.editor.start({**self.values, "extractor_image": "latest"})
            with patch.object(self.mac, "job_records", return_value=[{"active": True}]), self.assertRaises(ValueError):
                self.editor.start(self.values)
            start.assert_not_called()

    def test_first_app_location_needs_neither_config_nor_vm_and_does_not_enroll(self):
        self.config_file.unlink()
        (self.app / "Contents").mkdir()
        (self.app / "Contents/Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "com.eigenlabs.openrsi.dev", "CFBundleShortVersionString": "0.1.0"}))
        with patch.object(components.jobs, "start") as start:
            result = self.editor.start({"app": str(self.app), "assets": "", "extractor_image": ""})
            start.assert_not_called()
        self.assertEqual(result["state"], "saved")
        self.assertEqual(self.editor.selections()["app"], str(self.app.resolve()))
        self.assertFalse(self.config_file.exists())
        self.assertIn("enrollment", result["message"])


if __name__ == "__main__":
    unittest.main()
