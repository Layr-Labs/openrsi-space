"""The distributable includes verified VM bytes and committed source only."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tarfile
import unittest
from unittest.mock import patch

import test_runtime_updates as fixtures

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = "tools/local-dashboard/index.html"
with patch.object(sys, "path", [str(ROOT / "tools/local-dashboard"), *sys.path]):
    spec = importlib.util.spec_from_file_location("package_manager_test", ROOT / "script/package_manager.py")
    package = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(package)


class ManagerBundleTest(unittest.TestCase):
    archive = fixtures.RuntimeUpdateTest.archive
    envelope = fixtures.RuntimeUpdateTest.envelope
    sign = fixtures.RuntimeUpdateTest.sign
    byte_release = fixtures.RuntimeUpdateTest.byte_release

    def setUp(self):
        fixtures.RuntimeUpdateTest.setUp(self)
        self.byte_release()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        manifest = self.repo / package.MANIFEST
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes((self.imported / "mac-runtime-release.json").read_bytes())
        dashboard = self.repo / DASHBOARD
        self.dashboard_source = (ROOT / DASHBOARD).read_bytes()
        dashboard.write_bytes(self.dashboard_source)
        launcher = self.repo / "start-manager"
        launcher.write_text("#!/bin/sh\necho manager\n")
        launcher.chmod(0o755)
        for args in (["init", "-q"], ["add", "."],
                     ["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                      "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        # Neither untracked secrets nor later working edits belong in a release.
        (self.repo / ".env").write_text("SECRET=must-not-ship")
        manifest.write_text("uncommitted invalid metadata")
        dashboard.write_bytes(self.dashboard_source + b"\n<!-- uncommitted dashboard edit -->\n")
        self.output = self.root / "manager.tar.gz"
        for name, value in (
            ("release_from", fixtures.runtime.release_from),
            ("fetch_component", lambda component, directory:
                fixtures.runtime.fetch_component(component, directory, self.imported)),
        ):
            setting = patch.object(package, name, value)
            setting.start()
            self.addCleanup(setting.stop)

    def test_package_contains_matching_signed_vm_and_executable_launcher(self):
        release_id = package.build_bundle(self.repo, self.output, self.root / "cache")
        self.assertEqual(release_id, self.release["id"])
        with tarfile.open(self.output) as archive:
            names = archive.getnames()
            prefix = package.PREFIX + "/"
            self.assertNotIn(prefix + ".env", names)
            self.assertFalse(any("/.git/" in name for name in names))
            self.assertTrue(archive.getmember(prefix + "start-manager").mode & 0o100)
            page = archive.extractfile(prefix + DASHBOARD).read()
            self.assertTrue(page == self.dashboard_source, "Bundle changed the committed dashboard bytes")
            self.assertIn(b'<meta name="dashboard-token" content="__DASHBOARD_TOKEN__">', page)
            raw = archive.extractfile(prefix + package.MANIFEST).read()
            self.assertEqual(fixtures.runtime.release_from(raw)["id"], self.release["id"])
            for key in ("vm", "pins"):
                self.assertEqual(
                    archive.extractfile(prefix + "bundled-runtime/" + self.release[key]["name"]).read(),
                    (self.imported / self.release[key]["name"]).read_bytes())
            self.assertEqual(archive.extractfile(prefix + "bundled-runtime/mac-runtime-release.json").read(), raw)

    def test_corruption_rejected_without_leaving_downloadable_output(self):
        (self.imported / self.release["vm"]["name"]).write_bytes(b"bad VM")
        with self.assertRaises(ValueError):
            package.build_bundle(self.repo, self.output, self.root / "cache")
        self.assertFalse(self.output.exists())

    def test_existing_bundle_is_preserved(self):
        self.output.write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "existing bundle"):
            package.build_bundle(self.repo, self.output, self.root / "cache")
        self.assertEqual(self.output.read_bytes(), b"keep")
