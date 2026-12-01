"""Release notices are authenticated and never download or activate runtimes."""
import importlib.util
from pathlib import Path
import plistlib
import sys
from unittest.mock import Mock, patch
import unittest

import test_runtime_updates as fixtures
runtime = fixtures.runtime

DASH = Path(__file__).resolve().parents[1] / 'tools/local-dashboard'
with patch.object(sys, 'path', [str(DASH), *sys.path]):
    spec = importlib.util.spec_from_file_location('runtime_setup_test', DASH / 'runtime_setup.py')
    setup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup)


class RuntimeSetupTest(unittest.TestCase):
    archive = fixtures.RuntimeUpdateTest.archive
    envelope = fixtures.RuntimeUpdateTest.envelope
    sign = fixtures.RuntimeUpdateTest.sign

    def setUp(self):
        fixtures.RuntimeUpdateTest.setUp(self)
        bootstrap = patch.object(setup, "BOOTSTRAP", runtime.BOOTSTRAP)
        bootstrap.start()
        self.addCleanup(bootstrap.stop)
        remember = patch.object(setup, "remember_release", side_effect=runtime.remember_release)
        remember.start()
        self.addCleanup(remember.stop)
        docker = patch.object(setup.subprocess, "run", side_effect=FileNotFoundError("Docker unavailable"))
        docker.start()
        self.addCleanup(docker.stop)

    def test_byte_runtime_does_not_probe_docker_for_an_extractor(self):
        with patch.object(setup.subprocess, "run") as run:
            status = setup.extractor_status({}, {"result_transport": "openrsi.byte-export/1"})
        run.assert_not_called()
        self.assertFalse(status["required"])
        self.assertTrue(status["compatible"])

    def test_extractor_reports_actual_image_and_vm_match(self):
        expected = self.release["extractor"]["image"]
        runner = {**self.runner, "extractor_image": expected}
        for actual, architecture, matches in [(expected, "arm64", True),
                                              ("sha256:" + "c" * 64, "arm64", False),
                                              (expected, "amd64", False)]:
            with self.subTest(actual=actual, architecture=architecture):
                result = Mock(returncode=0, stdout=runtime.canonical(
                    {"id": actual, "architecture": architecture, "os": "linux"}).decode())
                with patch.object(setup.subprocess, "run", return_value=result) as inspect:
                    status = setup.extractor_status(runner, self.release)
                self.assertEqual(status["digest"], actual)
                self.assertEqual(status["compatible"], matches)
                self.assertTrue(status["present"])
                self.assertEqual(inspect.call_args.args[0][-1], expected)
                self.assertNotIn("needs_download", status)

    def test_missing_extractor_is_distinct_from_unavailable_docker(self):
        expected = self.release["extractor"]["image"]
        runner = {**self.runner, "extractor_image": expected}
        result = Mock(returncode=1, stderr="Error response from daemon: No such image: " + expected)
        with patch.object(setup.subprocess, "run", return_value=result):
            status = setup.extractor_status(runner, self.release)
        self.assertFalse(status["compatible"])
        self.assertFalse(status["present"])
        self.assertTrue(status["needs_download"])
        self.assertIsNone(status["digest"])
        result.stderr = "Cannot connect to the Docker daemon"
        with patch.object(setup.subprocess, "run", return_value=result):
            status = setup.extractor_status(runner, self.release)
        self.assertIsNone(status["compatible"])
        self.assertIsNone(status["present"])
        self.assertIn("Start Docker", status["message"])
        self.assertNotIn("needs_download", status)

    def test_extractor_without_known_vm_does_not_claim_compatibility(self):
        result = Mock(returncode=0, stdout=runtime.canonical(
            {"id": self.runner["extractor_image"], "architecture": "arm64", "os": "linux"}).decode())
        with patch.object(setup.subprocess, "run", return_value=result):
            status = setup.extractor_status(self.runner, None)
        self.assertTrue(status["present"])
        self.assertIsNone(status["compatible"])

    def prepare_check(self):
        runtime.jobs.write(self.updater.directory / 'check-request.json',
                           {'config': self.config, 'channel': 'https://updates.example/runtime.json'})

    def check(self):
        raw = self.envelope(self.release)
        # Use the fixture verifier's ephemeral test key.
        with patch.object(setup, 'release_from', side_effect=runtime.release_from), \
                patch.object(setup.urllib.request, 'urlopen') as open_url, \
                patch.object(setup, 'compatible', return_value=self.runner):
            open_url.return_value.__enter__.return_value.read.return_value = raw
            setup.check_release(self.updater.directory)

    def prepare_installed(self):
        app = self.root / "OpenRSICoreDev.app"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(
            {"CFBundleShortVersionString": "1.0", "CFBundleVersion": "7"}))
        self.runner["app"] = str(app)
        runtime.jobs.write(self.old_assets / "runner.json", self.runner)
        for name, raw in self.files.items():
            (self.old_assets / name).write_bytes(raw)
        runtime.remember_release(self.updater.directory, self.envelope(self.release))

    def test_installed_versions_survive_new_release_and_check_app_on_disk(self):
        self.prepare_installed()
        newer = {**self.release, "sequence": 3, "id": "test-v3", "label": "VM v3",
                 "os_image_hash": "3" * 64}
        raw = self.envelope(newer)
        (self.updater.directory / "release.json").write_bytes(raw)
        runtime.jobs.write(self.updater.directory / "selected.json", newer)
        with patch.object(setup, "release_from", side_effect=runtime.release_from), \
                patch.object(setup, "check_app") as verify:
            status = setup.RuntimeSetup(self.updater).status()
        self.assertEqual(status["app"]["version"], "1.0")
        self.assertEqual(status["app"]["build"], "7")
        self.assertEqual(status["vm"]["release_id"], self.release["id"])
        self.assertEqual(status["vm"]["version"], self.release["label"])
        self.assertTrue(status["pair"]["compatible"])
        verify.assert_called_once_with(self.runner, self.release)

    def test_pair_mismatch_and_untrusted_vm_metadata(self):
        self.prepare_installed()
        manager = setup.RuntimeSetup(self.updater)
        with patch.object(setup, "release_from", side_effect=runtime.release_from), \
                patch.object(setup, "check_app", side_effect=ValueError("Different approved app")):
            status = manager.status()
        self.assertFalse(status["pair"]["compatible"])
        self.assertIn("System updates", status["pair"]["message"])
        for path in (self.updater.directory / "releases").glob("*.json"):
            path.unlink()
        (self.updater.directory / "release.json").write_bytes(runtime.canonical(self.release))
        runtime.jobs.write(self.updater.directory / "selected.json", self.release)
        with patch.object(setup, "release_from", side_effect=runtime.release_from), \
                patch.object(setup, "check_app") as verify:
            status = manager.status()
        verify.assert_not_called()
        self.assertIsNone(status["pair"]["compatible"])
        self.assertIsNone(status["vm"]["version"])
        self.assertEqual(status["vm"]["digest"], self.release["os_image_hash"])

    def test_latest_signed_approval_for_same_vm_supersedes_bundled_metadata(self):
        self.prepare_installed()
        newer = {**self.release, "sequence": self.release["sequence"] + 1,
                 "runner": {**self.release["runner"], "cdhashes": ["a" * 64, "b" * 64]}}
        (self.updater.directory / "release.json").write_bytes(self.envelope(newer))
        with patch.object(setup, "release_from", side_effect=runtime.release_from), \
                patch.object(setup, "check_app") as verify:
            status = setup.RuntimeSetup(self.updater).status()
        verify.assert_called_once_with(self.runner, newer)
        self.assertTrue(status["pair"]["compatible"])
        self.assertEqual(status["vm"]["release_id"], self.release["id"])
        # An unsigned cache cannot add another app, even with a higher sequence.
        unsigned = {**newer, "sequence": newer["sequence"] + 1,
                    "runner": {**newer["runner"], "cdhashes": ["c" * 64]}}
        (self.updater.directory / "release.json").write_bytes(runtime.canonical(unsigned))
        with patch.object(setup, "release_from", side_effect=runtime.release_from), \
                patch.object(setup, "check_app") as verify:
            setup.RuntimeSetup(self.updater).status()
        verify.assert_called_once_with(self.runner, self.release)

    def test_check_advertises_release_without_downloading_or_switching(self):
        before = self.config_file.read_bytes()
        self.prepare_check()
        self.check()
        status = runtime.jobs.read(self.updater.directory / 'check.json')
        self.assertEqual(status['state'], 'available')
        self.assertTrue(status['compatible'])
        self.assertEqual(self.config_file.read_bytes(), before)
        self.assertFalse((self.updater.directory / self.release['id']).exists())
        self.assertFalse((self.updater.directory / (self.release['id']+'-downloads')).exists())

    def test_unlisted_signed_app_reports_approval_without_claiming_compatibility(self):
        self.prepare_installed()
        with patch.object(setup, "release_from", side_effect=runtime.release_from), \
                patch.object(setup, "check_app", side_effect=setup.AppApprovalRequired()):
            status = setup.RuntimeSetup(self.updater).status()
        self.assertFalse(status["pair"]["compatible"])
        self.assertEqual(status["pair"]["status"], "approval_required")
        self.assertIn("signature is valid", status["pair"]["message"])
        self.prepare_check()
        before = self.config_file.read_bytes()
        with patch.object(setup, "release_from", side_effect=runtime.release_from), \
                patch.object(setup.urllib.request, "urlopen") as open_url, \
                patch.object(setup, "compatible", side_effect=setup.AppApprovalRequired()):
            open_url.return_value.__enter__.return_value.read.return_value = self.envelope(self.release)
            setup.check_release(self.updater.directory)
        record = runtime.jobs.read(self.updater.directory / "check.json")
        self.assertEqual(record["state"], "approval_required")
        self.assertFalse(record["compatible"])
        self.assertEqual(self.config_file.read_bytes(), before)

    def test_unsigned_channel_cannot_advertise_or_replace_cached_release(self):
        self.prepare_check()
        with patch.object(setup.urllib.request, 'urlopen') as open_url:
            open_url.return_value.__enter__.return_value.read.return_value = runtime.canonical(self.release)
            setup.check_release(self.updater.directory)
        self.assertEqual(runtime.jobs.read(self.updater.directory / 'check.json')['state'], 'failed')
        self.assertFalse((self.updater.directory / 'selected.json').exists())

    def test_incompatible_app_is_reported_without_activation(self):
        self.prepare_check()
        with patch.object(setup, 'release_from', side_effect=runtime.release_from), \
                patch.object(setup.urllib.request, 'urlopen') as open_url, \
                patch.object(setup, 'compatible', side_effect=ValueError('Update the app separately')):
            open_url.return_value.__enter__.return_value.read.return_value = self.envelope(self.release)
            setup.check_release(self.updater.directory)
        status = runtime.jobs.read(self.updater.directory / 'check.json')
        self.assertEqual(status['state'], 'attention')
        self.assertFalse(status['compatible'])
        self.assertEqual(runtime.jobs.read(self.config_file), self.config)

    def test_daily_checks_and_manual_refresh_are_coalesced(self):
        manager = setup.RuntimeSetup(self.updater)
        with patch.object(setup.jobs, 'start', return_value=Mock(poll=Mock(return_value=None))) as start:
            manager.check()
            manager.check(force=True)
            start.assert_called_once()
        manager.process = None
        runtime.jobs.write(manager.directory / 'check.json', {'state':'current', 'attempted_at':setup.time.time()})
        with patch.object(setup.jobs, 'start', return_value=Mock(poll=Mock(return_value=None))) as start:
            manager.check()
            start.assert_not_called()
            manager.check(force=True)
            start.assert_called_once()

    def test_prepared_vm_is_visible_before_app_configuration(self):
        self.prepare_installed()
        self.config_file.unlink()
        self.mac.config = Mock(side_effect=ValueError("Not configured"))
        download = Mock(status=Mock(return_value={
            "state": "ready", "active": False, "assets": str(self.old_assets)}))
        with patch.object(setup, "release_from", side_effect=runtime.release_from), \
                patch.object(setup, "check_app") as verify:
            status = setup.RuntimeSetup(self.updater, download).status()
        verify.assert_not_called()
        self.assertTrue(status["vm"]["present"])
        self.assertEqual(status["vm"]["release_id"], self.release["id"])
        self.assertEqual(status["assets"], str(self.old_assets))
        self.assertFalse(status["app"]["present"])
        self.assertIn("VM prepared", status["pair"]["message"])
        self.assertFalse(self.config_file.exists())

    def test_first_launch_preparation_does_not_race_daily_update_check(self):
        download = Mock(status=Mock(return_value={"state": "downloading", "active": True}))
        manager = setup.RuntimeSetup(self.updater, download)
        with patch.object(setup.jobs, "start") as start:
            manager.check()
            start.assert_not_called()

    def test_check_rejects_rollback_after_previously_seen_release(self):
        self.prepare_check()
        self.check()
        self.release['sequence'] = 1
        self.check()
        self.assertIn('rollback', runtime.jobs.read(self.updater.directory / 'check.json')['error'])


if __name__ == '__main__':
    unittest.main()
