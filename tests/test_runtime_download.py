"""First setup prepares the runtime, preserving app and enrollment."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace

import test_runtime_updates as fixtures

DASH = Path(__file__).resolve().parents[1] / 'tools/local-dashboard'
with patch.object(sys, 'path', [str(DASH), *sys.path]):
    spec = importlib.util.spec_from_file_location('runtime_download_test', DASH / 'runtime_download.py')
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)


class RuntimeDownloadTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.download = runtime.RuntimeDownload(self.root)
        self.download.directory.mkdir(parents=True)
        for name, value in (
            ("fetch_release_channel", Mock(side_effect=runtime.ReleaseChannelUnavailable("Offline"))),
            ("installed_app", Mock(return_value=None)),
        ):
            setting = patch.object(runtime, name, value)
            setting.start()
            self.addCleanup(setting.stop)

    def test_prepares_runtime_without_app_or_enrollment(self):
        app = self.root / 'OpenRSICoreDev.app'
        app.mkdir()
        (app / 'signed').write_bytes(b'original')
        config = self.root / 'config.json'
        config.write_text('{"enrollment":"keep"}')
        assets = self.download.directory / 'vm'
        assets.mkdir()
        (assets / 'manifest.json').write_text('{}')
        with patch.object(runtime, 'stage_runtime', return_value=assets) as stage:
            runtime.download(self.download.directory)
        self.assertEqual(stage.call_args.args[1], self.download.directory.resolve())
        status = self.download.status()
        self.assertEqual(status['state'], 'ready')
        self.assertEqual(status['assets'], str(assets))
        self.assertEqual(status['install_directory'], str(assets))
        self.assertEqual(status['download_directory'],
                         str(self.download.directory / (status['release_id'] + '-downloads')))
        self.assertEqual(status['distribution'], 'github-releases')
        self.assertEqual(len(status['download_sources']), 2)
        self.assertEqual({source['key'] for source in status['download_sources']}, {'vm', 'pins'})
        self.assertTrue(all(source['url'].startswith('https://github.com/Layr-Labs/enchantment/releases/')
                            for source in status['download_sources']))
        self.assertNotIn('app', status)
        self.assertEqual((app / 'signed').read_bytes(), b'original')
        self.assertEqual(config.read_text(), '{"enrollment":"keep"}')

    def test_repeated_start_reuses_worker_and_restart_reports_interruption(self):
        with patch.object(runtime.shutil, 'which', return_value='/bin/tool'), \
                patch.object(runtime.jobs, 'start', return_value=Mock(poll=Mock(return_value=None))) as start:
            self.assertTrue(self.download.start()['active'])
            self.assertTrue(self.download.start()['active'])
            start.assert_called_once()
        restarted = runtime.RuntimeDownload(self.root)
        self.assertEqual(restarted.status()['state'], 'failed')
        self.assertIn('interrupted', restarted.status()['error'])

    def test_failed_preparation_retains_retryable_outcome(self):
        with patch.object(runtime, 'stage_runtime', side_effect=ValueError('checksum mismatch')):
            with self.assertRaisesRegex(ValueError, 'checksum'):
                runtime.download(self.download.directory)
        self.assertEqual(self.download.status()['state'], 'failed')
        with patch.object(runtime.shutil, 'which', return_value='/bin/tool'), \
                patch.object(runtime.jobs, 'start', return_value=Mock(poll=Mock(return_value=None))):
            self.assertTrue(self.download.start()['active'])

    def test_byte_transfer_release_download_does_not_require_docker(self):
        with patch.object(runtime.shutil, 'which', side_effect=lambda name: '/bin/gh' if name == 'gh' else None), \
                patch.object(runtime.jobs, 'start', return_value=Mock(poll=Mock(return_value=None))) as start:
            self.assertTrue(self.download.start()['active'])
            start.assert_called_once()

    def test_uncached_download_requires_github_cli(self):
        with patch.object(runtime.shutil, 'which', return_value=None), \
                patch.object(runtime, 'stage_runtime') as stage:
            with self.assertRaisesRegex(ValueError, 'GitHub CLI'):
                runtime.download(self.download.directory)
            stage.assert_not_called()
        self.assertEqual(self.download.status()["state"], "failed")

    def test_new_download_paths_are_relative_to_the_workspace(self):
        workspace = self.root / "local-data"
        manager = runtime.RuntimeDownload(self.root / "private-state", workspace)
        status = manager.status()
        self.assertEqual(status["install_directory"], str(workspace / "runtime" / status["release_id"]))
        self.assertEqual(status["download_directory"], str(workspace / "downloads" / status["release_id"]))

    def test_first_launch_skips_configured_hosts_and_other_platforms(self):
        config = self.root / "mac-config.json"
        mac = SimpleNamespace(config_file=config)
        with patch.object(runtime.sys, "platform", "linux"), patch.object(self.download, "start") as start:
            self.download.prepare_default(mac)
            start.assert_not_called()
        with patch.object(runtime.sys, "platform", "darwin"), patch.object(self.download, "start") as start:
            self.download.prepare_default(mac)
            start.assert_called_once()
        config.write_text('{"assets":"/keep/my/vm","enrollment":"/keep"}')
        before = config.read_bytes()
        with patch.object(runtime.sys, "platform", "darwin"), patch.object(self.download, "start") as start:
            self.download.prepare_default(mac)
            start.assert_not_called()
        self.assertEqual(config.read_bytes(), before)

    def test_startup_failure_is_visible_without_crashing_server(self):
        mac = SimpleNamespace(config_file=self.root / "no-config.json")
        with patch.object(runtime.sys, "platform", "darwin"), \
                patch.object(self.download, "start", side_effect=ValueError("GitHub access required")):
            self.download.prepare_default(mac)
        self.assertEqual(self.download.status()["state"], "failed")
        self.assertEqual(self.download.status()["error"], "GitHub access required")

    def test_old_ready_record_is_not_labelled_as_new_pinned_release(self):
        assets = self.root / "old-vm"
        assets.mkdir()
        (assets / "manifest.json").write_text("{}")
        runtime.jobs.write(self.download.directory / "progress.json",
                           {"state": "ready", "release_id": "older-release", "assets": str(assets)})
        self.assertEqual(self.download.status()["state"], "missing")
        self.assertTrue(assets.is_dir())


class BundledRuntimeTest(unittest.TestCase):
    archive = fixtures.RuntimeUpdateTest.archive
    envelope = fixtures.RuntimeUpdateTest.envelope
    sign = fixtures.RuntimeUpdateTest.sign
    byte_release = fixtures.RuntimeUpdateTest.byte_release

    def setUp(self):
        fixtures.RuntimeUpdateTest.setUp(self)
        self.byte_release()
        self.download = runtime.RuntimeDownload(self.state, self.root / "workspace", bundle=self.imported)
        for name, value in (
            ("BOOTSTRAP", self.imported / "mac-runtime-release.json"),
            ("release_from", fixtures.runtime.release_from),
            ("stage_runtime", fixtures.runtime.stage_runtime),
            ("fetch_release_channel", Mock(side_effect=runtime.ReleaseChannelUnavailable("Offline"))),
            ("installed_app", Mock(return_value=None)),
        ):
            setting = patch.object(runtime, name, value)
            setting.start()
            self.addCleanup(setting.stop)

    def run_bundle(self):
        with patch.object(runtime.shutil, "which", return_value=None), \
                patch.object(runtime.jobs, "start", return_value=Mock(poll=Mock(return_value=None))) as start:
            self.assertTrue(self.download.start()["active"])
            start.assert_called_once()
        self.download.process = None
        with patch.object(fixtures.runtime, "command", side_effect=AssertionError("Unexpected external command")):
            runtime.download(self.download.directory)

    def test_verified_bundle_prepares_offline_and_reuses_ready_vm(self):
        self.run_bundle()
        status = self.download.status()
        self.assertEqual(status["state"], "ready")
        self.assertTrue(status["bundled"])
        assets = Path(status["assets"])
        self.assertEqual(assets, self.root / "workspace" / "runtime" / self.release["id"])
        self.assertEqual((assets / "Image").read_bytes(), self.files["Image"])
        fixtures.runtime.verify_vm(assets, self.release)
        with patch.object(runtime.jobs, "start") as start:
            self.assertEqual(self.download.start()["state"], "ready")
            start.assert_not_called()
        # Bundle setup does not change the existing enrolled host.
        self.assertEqual(fixtures.runtime.jobs.read(self.config_file), self.config)

    def test_corrupt_bundle_does_not_install_and_can_be_retried(self):
        archive = self.imported / self.release["vm"]["name"]
        good = archive.read_bytes()
        archive.write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            self.run_bundle()
        self.assertEqual(self.download.status()["state"], "failed")
        self.assertFalse(Path(self.download.status()["install_directory"]).exists())
        archive.write_bytes(good)
        self.run_bundle()
        self.assertEqual(self.download.status()["state"], "ready")

    def newer_release(self, **changes):
        return {**self.release, "sequence": self.release["sequence"] + 1,
                "id": "newer-vm", "label": "Newer compatible VM", **changes}

    def test_first_setup_fetches_channel_before_downloading_newer_vm(self):
        newer = self.newer_release()
        # A different archive cannot be imported from the older bundled VM.
        newer["vm"] = {**newer["vm"], "name": "new-vm.tar.gz"}
        assets = self.root / "prepared"
        assets.mkdir()
        (assets / "manifest.json").write_text("{}")
        with patch.object(runtime.jobs, "start", return_value=Mock(poll=Mock(return_value=None))):
            self.download.start()
        self.download.process = None
        with patch.object(runtime, "fetch_release_channel", return_value=self.envelope(newer)) as channel, \
                patch.object(runtime, "stage_runtime", return_value=assets) as stage:
            runtime.download(self.download.directory)
        channel.assert_called_once_with(None)
        self.assertEqual(stage.call_args.args[0], newer)
        self.assertIsNone(stage.call_args.kwargs["imported"])
        status = self.download.status()
        self.assertEqual(status["release_id"], newer["id"])
        self.assertEqual(status["available"], newer["label"])
        self.assertEqual(status["state"], "ready")
        self.assertFalse(status["bundled"])
        self.assertIn(newer["vm"]["name"], status["download_sources"][0]["url"])

    def test_offline_fallback_notice_and_ready_reuse(self):
        self.run_bundle()
        self.assertIn("Could not check", self.download.status()["notice"])
        with patch.object(runtime, "fetch_release_channel") as channel:
            self.assertEqual(self.download.start()["state"], "ready")
        channel.assert_not_called()

    def test_invalid_signature_and_rollback_never_download_or_fall_back(self):
        bad_signature = json.loads(self.envelope(self.newer_release()))
        bad_signature["signature"] = "00" * 64
        payloads = [
            json.dumps(bad_signature).encode(),
            self.envelope({**self.release, "sequence": self.release["sequence"] - 1}),
            self.envelope({**self.release, "label": "Conflicting release"}),
        ]
        for raw in payloads:
            with self.subTest(raw=raw[:20]), \
                    patch.object(runtime, "fetch_release_channel", return_value=raw), \
                    patch.object(runtime, "stage_runtime") as stage:
                with self.assertRaises(ValueError):
                    runtime.download(self.download.directory)
                stage.assert_not_called()
                self.assertEqual(self.download.status()["state"], "failed")

    def test_new_host_requirements_keep_compatible_release_and_explain_update(self):
        newer = self.newer_release(host_features=[*self.release["host_features"], "future-host-feature"])
        self.download.directory.mkdir(parents=True)
        with patch.object(runtime, "fetch_release_channel", return_value=self.envelope(newer)):
            selected, notice = runtime.choose_release(self.download.directory, None, None)
        self.assertEqual(selected, self.release)
        self.assertIn("updated manager or host", notice)
        self.assertFalse((self.download.directory / "release.json").exists())

    def test_installed_app_must_match_newest_release(self):
        newer = self.newer_release()
        self.download.directory.mkdir(parents=True)
        calls = []
        def check(runner, release):
            calls.append(runner["app"])
            if release["id"] == newer["id"]:
                raise ValueError("Install the matching Mac app from Iru Self Service.")
        with patch.object(runtime, "fetch_release_channel", return_value=self.envelope(newer)), \
                patch.object(runtime, "check_app", side_effect=check):
            selected, notice = runtime.choose_release(self.download.directory, None, "/Applications/OpenRSICoreDev.app")
        self.assertEqual(selected, self.release)
        self.assertEqual(len(calls), 2)
        self.assertIn("Iru Self Service", notice)

    def test_retry_cannot_roll_back_newly_selected_release(self):
        newer = self.newer_release()
        self.download.directory.mkdir(parents=True)
        with patch.object(runtime, "fetch_release_channel", return_value=self.envelope(newer)):
            selected, _ = runtime.choose_release(self.download.directory, None, None)
        with patch.object(runtime, "fetch_release_channel", return_value=self.envelope(self.release)):
            with self.assertRaisesRegex(ValueError, "rollback"):
                runtime.choose_release(self.download.directory, None, None)
        self.assertEqual(runtime.selected_release(self.download.directory), selected)

    def test_prepared_release_is_visible_to_system_compatibility_checks(self):
        import runtime_setup
        newer = self.newer_release()
        self.download.directory.mkdir(parents=True)
        raw = self.envelope(newer)
        (self.download.directory / "release.json").write_bytes(raw)
        with patch.object(runtime_setup, "release_from", fixtures.runtime.release_from):
            installed = runtime_setup.installed_release(self.state / "runtime-updates", self.manifest)
        self.assertEqual(installed["id"], newer["id"])
