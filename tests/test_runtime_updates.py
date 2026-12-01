"""Runtime trust, failure recovery and switching without changing the approved app."""
import base64
import fcntl
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

DASH = Path(__file__).resolve().parents[1] / "tools/local-dashboard"
with patch.object(sys, "path", [str(DASH), *sys.path]):
    spec = importlib.util.spec_from_file_location("test_runtime_updates_module", DASH / "runtime_updates.py")
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)


class RuntimeUpdateTest(unittest.TestCase):
    def byte_release(self):
        self.release["result_transport"] = runtime.BYTE_EXPORT
        self.release["host_features"].append("byte-export-v1")
        self.release.pop("extractor")
        self.manifest["features"].append("byte-export-v1")
        self.files["manifest.json"] = runtime.canonical(self.manifest)
        self.release["vm"]["files"]["manifest.json"] = {
            "bytes": len(self.files["manifest.json"]),
            "sha256": hashlib.sha256(self.files["manifest.json"]).hexdigest()}
        self.archive()
        self.sign()

    def test_byte_release_needs_no_extractor_or_docker_load(self):
        self.byte_release()
        release = runtime.release_from((self.imported / "mac-runtime-release.json").read_bytes())
        with patch.object(runtime, "command") as command:
            target = runtime.stage_runtime(release, self.updater.directory, Mock(), self.imported)
        command.assert_not_called()
        self.assertTrue((target / "manifest.json").is_file())
        details = runtime.download_details(release, self.updater.directory)
        self.assertEqual([v["key"] for v in details["download_sources"]], ["vm", "pins"])
        self.assertNotIn("docker load", details["download_commands"]["github-releases"])
        self.assertFalse(runtime.extractor_required(release))

    def test_byte_profile_rejects_legacy_vm_even_with_matching_measurement_fields(self):
        self.byte_release()
        self.manifest["features"].remove("byte-export-v1")
        self.files["manifest.json"] = runtime.canonical(self.manifest)
        self.release["vm"]["files"]["manifest.json"] = {
            "bytes": len(self.files["manifest.json"]),
            "sha256": hashlib.sha256(self.files["manifest.json"]).hexdigest()}
        self.archive()
        with self.assertRaisesRegex(ValueError, "transport"):
            runtime.stage_runtime(self.release, self.updater.directory, Mock(), self.imported)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.imported = self.root / "downloaded"
        self.imported.mkdir()
        self.old_assets = self.root / "old-vm"
        self.old_assets.mkdir()
        self.state = self.root / "private"
        self.state.mkdir()
        self.config_file = self.state / "config.json"
        self.config = {"assets": str(self.old_assets), "state": str(self.state),
                       "pins": "/existing/pins", "python": sys.executable,
                       "enchantment": "/existing/host", "source": "/existing/publisher"}
        self.runner = {"app": "/IT-approved/OpenRSIRunner.app", "enrollment": "/private/enrollment",
                       "app_id": "SLDQ2GJ6TL.com.eigenlabs.openrsi.dev",
                       "cdhashes": ["a" * 64], "gvproxy": "/existing/gvproxy", "extractor_image": "sha256:" + "b" * 64}
        runtime.jobs.write(self.config_file, self.config)
        runtime.jobs.write(self.old_assets / "runner.json", self.runner)
        runtime.jobs.write(self.old_assets / "manifest.json", {"os_image_hash": "0" * 64})
        self.mac = SimpleNamespace(config_file=self.config_file, workspace=self.root,
                                   config=lambda: runtime.jobs.read(self.config_file), job_records=lambda: [])
        self.updater = runtime.RuntimeUpdate(self.root, self.mac)
        self.updater.directory.mkdir()
        bootstrap = patch.object(runtime, "BOOTSTRAP", Path(__file__).with_name("fixtures") / "runtime-bootstrap-v1.json")
        bootstrap.start()
        self.addCleanup(bootstrap.stop)
        self.release = runtime.release_from(runtime.read(runtime.BOOTSTRAP))
        self.release.update(sequence=2, id="test-v2", os_image_hash="1" * 64, replaces=["0" * 64])
        self.release["runner"]["cdhashes"] = ["a" * 64]
        pins = b'{"new":"pins"}'
        self.release["runtime_sha256"] = hashlib.sha256(pins).hexdigest()
        self.manifest = {"purpose": "openrsi.dsmack-runtime.v1", "official": False,
                         "features": ["harness-build-v2"], "problem_publisher": self.release["publisher_public_key"],
                         **{k: self.release[k] for k in ("os_image_hash", "runtime_sha256", "dsmack_revision")}}
        self.files = {"manifest.json": runtime.canonical(self.manifest),
                      "Image": b"kernel", "initramfs.cpio.gz": b"initrd",
                      "rootfs.squashfs.verity": b"filesystem", "scratch-template.ext4": b"\0" * 8192}
        self.release["vm"].update(name="test-vm.tar.gz", root="test-vm", files={
            name: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in self.files.items()})
        self.archive()
        (self.imported / self.release["pins"]["name"]).write_bytes(pins)
        self.release["pins"].update(bytes=len(pins), sha256=hashlib.sha256(pins).hexdigest())
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
        setting = patch.object(runtime, "PUBLIC_KEY", public)
        setting.start()
        self.addCleanup(setting.stop)
        self.sign()
        runtime.jobs.write(self.updater.directory / "request.json",
                           {"config": self.config, "config_sha256": runtime.digest(self.config_file),
                            "imported": str(self.imported), "channel": None})

    def archive(self, extra=None):
        archive = self.imported / self.release["vm"]["name"]
        with tarfile.open(archive, "w:gz") as bundle:
            for name, raw in self.files.items():
                info = tarfile.TarInfo("test-vm/" + name)
                info.size = len(raw)
                bundle.addfile(info, io.BytesIO(raw))
            if extra:
                bundle.addfile(extra)
        self.release["vm"].update(bytes=archive.stat().st_size, sha256=runtime.digest(archive))

    def envelope(self, release):
        payload = runtime.canonical(release)
        return runtime.canonical({"payload": base64.b64encode(payload).decode(),
                                  "signature": self.key.sign(runtime.DOMAIN + payload).hex()})

    def sign(self):
        (self.imported / "mac-runtime-release.json").write_bytes(self.envelope(self.release))

    def use_ghcr(self):
        self.release["distribution"] = {"type": "ghcr", **{
            key: {"repository": "ghcr.io/layr-labs/" + package, "tag": "qualified-v1",
                  "digest": "sha256:" + digest * 64, "bytes": 123}
            for key, package, digest in (("vm", "openrsi-vm", "c"),
                                         ("extractor", "openrsi-result-extractor", "d"))}}

    def test_ghcr_descriptors_require_signed_allowed_repository_and_digest(self):
        self.use_ghcr()
        self.assertEqual(runtime.release_from(self.envelope(self.release)), self.release)
        for field, value in (("repository", "ghcr.io/other-org/vm"), ("digest", "latest"),
                             ("tag", "../other"), ("bytes", True)):
            bad = json.loads(json.dumps(self.release))
            bad["distribution"]["vm"][field] = value
            with self.assertRaisesRegex(ValueError, "Unsupported"):
                runtime.release_from(self.envelope(bad))
        details = runtime.download_details(self.release, self.updater.directory)
        self.assertEqual(details["distribution"], "github-releases")
        self.assertEqual([item["key"] for item in details["download_sources"]], ["vm", "extractor", "pins"])
        self.assertEqual(details["bytes"], sum(self.release[k]["bytes"] for k in runtime.release_components(self.release)))
        self.assertEqual(list(details["download_commands"]), ["github-releases"])
        self.assertTrue(all("/releases/download/" in source["url"] for source in details["download_sources"]))
        self.assertEqual(details["download_sources"][0]["digest"], "sha256:" + self.release["vm"]["sha256"])

    def test_historical_registry_release_downloads_verified_github_assets(self):
        self.use_ghcr()
        downloads = []
        def download(args, timeout):
            self.assertEqual(args[:3], ["gh", "release", "download"])
            name = args[args.index("--pattern") + 1]
            destination = Path(args[args.index("--dir") + 1]) / name
            destination.write_bytes((self.imported / name).read_bytes())
            downloads.append(name)
        with patch.object(runtime, "extractor_present", return_value=True), \
                patch.object(runtime, "command", side_effect=download):
            target = runtime.stage_runtime(self.release, self.updater.directory, Mock())
            runtime.verify_vm(target, self.release)
            self.assertEqual(downloads, [self.release[k]["name"] for k in ("vm", "pins")])
            (self.imported / self.release["vm"]["name"]).write_bytes(b"corrupted")
            with self.assertRaises(ValueError):
                runtime.stage_runtime(self.release, self.root / "another", Mock())
            self.assertFalse((self.root / "another" / self.release["id"]).exists())

    def test_historical_extractor_loads_archive_and_requires_approved_image_identity(self):
        self.use_ghcr()
        archive = self.imported / self.release["extractor"]["name"]
        with patch.object(runtime, "extractor_present", return_value=False), \
                patch.object(runtime, "fetch_component", return_value=archive) as fetch, \
                patch.object(runtime, "command") as command:
            with self.assertRaisesRegex(ValueError, "expected ARM64"):
                runtime.prepare_extractor(self.release, self.updater.directory, Mock())
            self.assertEqual(fetch.call_args.args[0], self.release["extractor"])
            command.assert_called_once_with(["docker", "load", "--input", str(archive)], timeout=600)

    def test_historical_registry_release_can_still_use_explicit_it_archive_import(self):
        self.use_ghcr()
        self.sign()
        with patch.object(runtime, "command") as command:
            self.stage()
        self.assertEqual(self.updater.status()["state"], "ready")
        command.assert_not_called()

    def stage(self):
        with patch.object(runtime, "compatible", return_value=self.runner), \
                patch.object(runtime, "extractor_present", return_value=True):
            runtime.update(self.updater.directory)

    def test_signed_and_bundled_metadata_reject_tampering_and_untrusted_signer(self):
        self.assertEqual(runtime.release_from(self.envelope(self.release)), self.release)
        tampered = json.loads(self.envelope(self.release))
        tampered["payload"] = base64.b64encode(runtime.canonical({**self.release, "sequence": 300})).decode()
        with self.assertRaisesRegex(ValueError, "signature"):
            runtime.release_from(runtime.canonical(tampered))
        with patch.object(runtime, "PUBLIC_KEY", "2" * 64), self.assertRaisesRegex(ValueError, "signature"):
            runtime.release_from(self.envelope(self.release))
        with self.assertRaisesRegex(ValueError, "signature"):
            runtime.release_from(runtime.canonical(self.release))
        self.assertEqual(runtime.release_from(runtime.read(runtime.BOOTSTRAP))["sequence"], 1)

    def test_new_requests_share_workspace_runtime_and_download_folders(self):
        with patch.object(runtime.jobs, "start", return_value=Mock(poll=Mock(return_value=None))):
            self.updater.start(str(self.imported))
        self.updater.process = None
        self.stage()
        target = self.root / "runtime" / self.release["id"]
        downloads = self.root / "downloads" / self.release["id"]
        self.assertTrue((target / "manifest.json").is_file())
        self.assertTrue((downloads / self.release["vm"]["name"]).is_file())
        self.assertEqual(Path(self.updater.status()["install_directory"]).resolve(), target.resolve())
        self.assertTrue(self.updater.activate())
        self.assertEqual(Path(runtime.jobs.read(self.config_file)["assets"]).resolve(), target.resolve())

    def test_update_keeps_app_enrollment_old_vm_and_waits_for_host_lock(self):
        old_runner = (self.old_assets / "runner.json").read_bytes()
        original = self.config_file.read_bytes()
        self.stage()
        self.assertEqual(self.updater.status()["state"], "ready")
        self.assertEqual(self.config_file.read_bytes(), original)
        with open(self.state / ".active-run.lock", "w") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertFalse(self.updater.activate())
        with patch.object(self.mac, "job_records", return_value=[
                {"active": False, "state": "unknown", "reviewed": False}]):
            self.assertFalse(self.updater.activate())
        self.assertTrue(self.updater.activate())
        new = runtime.jobs.read(self.config_file)
        self.assertNotEqual(new["assets"], self.config["assets"])
        self.assertEqual({k: v for k, v in new.items() if k not in ("assets", "pins")},
                         {k: v for k, v in self.config.items() if k not in ("assets", "pins")})
        new_runner = runtime.jobs.read(Path(new["assets"]) / "runner.json")
        for key in ("app", "enrollment", "app_id", "cdhashes", "gvproxy"):
            self.assertEqual(new_runner[key], self.runner[key])
        self.assertEqual((self.old_assets / "runner.json").read_bytes(), old_runner)
        self.assertEqual(runtime.jobs.read(self.updater.directory / "previous-config.json"), self.config)
        self.assertFalse(self.updater.activate())

    def test_config_change_during_download_prevents_switch(self):
        self.stage()
        changed = {**self.config, "source": "/new/publisher"}
        runtime.jobs.write(self.config_file, changed)
        self.assertFalse(self.updater.activate())
        self.assertEqual(runtime.jobs.read(self.config_file), changed)
        self.assertIn("configuration changed", self.updater.status()["error"])

    def test_interrupted_activation_reconciles_without_overwriting_backup(self):
        self.stage()
        pending = runtime.jobs.read(self.updater.directory / "pending.json")
        runtime.jobs.write(self.updater.directory / "previous-config.json", self.config)
        runtime.jobs.write(self.config_file, pending["next_config"])
        self.assertTrue(self.updater.activate())
        self.assertEqual(runtime.jobs.read(self.updater.directory / "previous-config.json"), self.config)

    def test_bad_download_does_not_extract_or_modify_config_and_retry_recovers(self):
        archive = self.imported / self.release["vm"]["name"]
        original = archive.read_bytes()
        archive.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.stage()
        self.assertEqual(runtime.jobs.read(self.config_file), self.config)
        self.assertFalse((self.updater.directory / self.release["id"]).exists())
        archive.write_bytes(original)
        self.stage()
        self.assertEqual(self.updater.status()["state"], "ready")
        # An interrupted worker can reuse verified files without downloading them again.
        with patch.object(runtime, "fetch_component", side_effect=AssertionError("unexpected download")):
            self.stage()

    def test_replayed_release_and_conflicting_sequence_are_rejected(self):
        self.stage()
        for replacement in ({**self.release, "sequence": 1},
                            {**self.release, "label": "changed"}):
            (self.imported / "mac-runtime-release.json").write_bytes(self.envelope(replacement))
            with self.assertRaisesRegex(ValueError, "rollback|conflicting"):
                self.stage()
        self.assertEqual(runtime.jobs.read(self.config_file), self.config)

    def test_unlisted_current_vm_is_not_downgraded(self):
        runtime.jobs.write(self.old_assets / "manifest.json", {"os_image_hash": "9" * 64})
        with self.assertRaisesRegex(ValueError, "does not replace"):
            self.stage()
        self.assertEqual(runtime.jobs.read(self.config_file), self.config)

    def test_archive_traversal_symlink_duplicate_and_missing_file_rejected(self):
        for name, kind in (("test-vm/../outside", tarfile.REGTYPE),
                           ("test-vm/link", tarfile.SYMTYPE),
                           ("test-vm/Image", tarfile.REGTYPE)):
            with self.subTest(name=name):
                entry = tarfile.TarInfo(name)
                entry.type = kind
                self.archive(entry)
                target = self.root / ("extract-" + str(len(list(self.root.iterdir()))))
                with self.assertRaisesRegex(ValueError, "Unexpected"):
                    runtime.extract_vm(self.imported / self.release["vm"]["name"], target, self.release["vm"])
        del self.files["Image"]
        self.archive()
        with self.assertRaisesRegex(ValueError, "missing"):
            runtime.extract_vm(self.imported / self.release["vm"]["name"], self.root / "missing", self.release["vm"])
        self.assertFalse((self.root / "outside").exists())

    def test_wrong_native_signature_or_cdhash_blocks_update(self):
        for codehash in ("a" * 64, "b" * 64):
            with self.subTest(codehash=codehash):
                with patch.object(runtime, "command", side_effect=[b"", f"CandidateCDHashFull sha256={codehash}\n".encode()]):
                    if codehash == "a" * 64:
                        runtime.check_app(self.runner, self.release)
                    else:
                        with self.assertRaisesRegex(ValueError, "different approved Mac app"):
                            runtime.check_app(self.runner, self.release)
        with patch.object(runtime, "command", side_effect=ValueError("signature failed")), \
                self.assertRaisesRegex(ValueError, "signature"):
            runtime.check_app(self.runner, self.release)

    def test_valid_configured_app_still_requires_published_release_approval(self):
        runner = {**self.runner, "cdhashes": ["c" * 64]}
        with patch.object(runtime, "command", side_effect=[
                b"", f"CandidateCDHashFull sha256={'c' * 64}\n".encode()]), \
                self.assertRaises(runtime.AppApprovalRequired):
            runtime.check_app(runner, self.release)
        with patch.object(runtime, "command", side_effect=ValueError("signature failed")), \
                self.assertRaises(ValueError) as rejected:
            runtime.check_app(runner, self.release)
        self.assertNotIsInstance(rejected.exception, runtime.AppApprovalRequired)

    def test_start_is_idempotent_and_restart_reports_interrupted_worker(self):
        with patch.object(runtime.jobs, "start", return_value=Mock(poll=Mock(return_value=None))) as spawn:
            self.assertTrue(self.updater.start()["active"])
            self.assertTrue(self.updater.start()["active"])
            spawn.assert_called_once()
        restarted = runtime.RuntimeUpdate(self.root, self.mac)
        self.assertIn("interrupted", restarted.status()["error"])

    def test_matching_installed_vm_does_not_download_or_change_config(self):
        runtime.jobs.write(self.old_assets / "manifest.json", self.manifest)
        self.config["pins"] = str(self.imported / self.release["pins"]["name"])
        self.runner["extractor_image"] = self.release["extractor"]["image"]
        runtime.jobs.write(self.config_file, self.config)
        runtime.jobs.write(self.updater.directory / "request.json",
                           {"config": self.config, "config_sha256": runtime.digest(self.config_file),
                            "imported": str(self.imported), "channel": None})
        with patch.object(runtime, "fetch_component", side_effect=AssertionError("unnecessary download")):
            self.stage()
        self.assertEqual(self.updater.status()["state"], "installed")
        self.assertEqual(runtime.jobs.read(self.config_file), self.config)

    def test_matching_vm_restores_missing_extractor_only(self):
        runtime.jobs.write(self.old_assets / "manifest.json", self.manifest)
        self.config["pins"] = str(self.imported / self.release["pins"]["name"])
        self.runner["extractor_image"] = self.release["extractor"]["image"]
        runtime.jobs.write(self.updater.directory / "request.json",
                           {"config": self.config, "config_sha256": runtime.digest(self.config_file),
                            "imported": str(self.imported), "channel": None})
        original_runner = (self.old_assets / "runner.json").read_bytes()
        archive = self.imported / self.release["extractor"]["name"]
        with patch.object(runtime, "compatible", return_value=self.runner), \
                patch.object(runtime, "extractor_present", side_effect=[False, True]), \
                patch.object(runtime, "fetch_component", return_value=archive) as fetch, \
                patch.object(runtime, "command") as command:
            runtime.update(self.updater.directory)
        fetch.assert_called_once_with(self.release["extractor"],
                                      self.updater.directory.resolve() / (self.release["id"] + "-downloads"),
                                      str(self.imported))
        command.assert_called_once_with(["docker", "load", "--input", str(archive)], timeout=600)
        self.assertEqual(self.updater.status()["state"], "installed")
        self.assertEqual((self.old_assets / "runner.json").read_bytes(), original_runner)
        self.assertFalse((self.updater.directory / self.release["id"]).exists())


if __name__ == "__main__":
    unittest.main()


class PublishedRuntimeTest(unittest.TestCase):
    def test_bundled_byte_transfer_release_has_a_valid_publisher_signature(self):
        raw = runtime.read(DASH / "runtime-releases/dev.json")
        release = runtime.release_from(raw)
        self.assertEqual(release["sequence"], 9)
        self.assertEqual(release["id"], "gpt-catalog-88152dd-16g")
        self.assertIn("287b1b6db24da436778d2b9872123186ff3488a3ce441876380c72988ef93ee5",
                      release["replaces"])
        self.assertIn("optional-token-budget-v1", release["host_features"])
        self.assertIn("sealed-results-v1", release["host_features"])
        self.assertIn("byte-export-v1", release["host_features"])
        self.assertEqual(release["result_transport"], "openrsi.byte-export/1")
        self.assertNotIn("extractor", release)
        self.assertNotIn("result-template.ext4", release["vm"]["files"])
        self.assertEqual(set(release["runner"]["cdhashes"]), {
            "de37b3fb62e6b8ab6ff0e2b93dadb75a81444d02d1907d8412db8ad3b9640a2b",
        })
        with patch.object(runtime, "PUBLIC_KEY", "2" * 64), self.assertRaisesRegex(ValueError, "signature"):
            runtime.release_from(raw)
        envelope = json.loads(raw)
        envelope["payload"] = base64.b64encode(runtime.canonical(
            {**release, "sequence": release["sequence"] + 1})).decode()
        with self.assertRaisesRegex(ValueError, "signature"):
            runtime.release_from(runtime.canonical(envelope))
