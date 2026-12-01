"""Quickstart checks with synthetic files/commands; never boot or enroll a Mac."""
import hashlib
import importlib.util
import json
from pathlib import Path
import plistlib
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

DASH = Path(__file__).resolve().parents[1] / "tools/local-dashboard"
with patch.object(sys, "path", [str(DASH), *sys.path]):
    spec = importlib.util.spec_from_file_location("dashboard_mac_checks", DASH / "mac_checks.py")
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)


class MacChecksTest(unittest.TestCase):
    def test_bundled_helper_uses_app_location_and_never_falls_back_when_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            app = Path(temporary) / "OpenRSICoreDev.app"
            helper = app / "Contents/Helpers/gvproxy"
            helper.parent.mkdir(parents=True)
            helper.write_bytes(b"fixture")
            helper.chmod(0o755)
            (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
                "OpenRSINetworkHelper": "bundled-gvproxy-v1"}))
            runner = {"app": str(app), "gvproxy": "/old/download/gvproxy"}
            self.assertEqual(checks.network_helper(runner), helper.resolve())
            helper.unlink()
            self.assertIsNone(checks.network_helper(runner))

    def test_security_parsing_does_not_infer_success(self):
        self.assertEqual(checks.sip_status(0, b"System Integrity Protection status: enabled.\n"), "pass")
        self.assertEqual(checks.sip_status(0, b"System Integrity Protection status: disabled."), "fail")
        self.assertEqual(checks.sip_status(0, b"System Integrity Protection status: unknown (Custom Configuration)."), "fail")
        self.assertEqual(checks.sip_status(1, b"System Integrity Protection status: enabled."), "manual")
        self.assertEqual(checks.full_security_status(0, b"Security Mode: Full Security\n"), "pass")
        self.assertEqual(checks.full_security_status(0, b"Security Mode: Reduced Security\n"), "fail")
        for code, raw in ((1, b"The tool requires running as root"), (None, b""),
                          (0, b"No downgrade flags"), (0, b"SIP enabled"),
                          (1, b"Security Mode: Full Security\n")):
            self.assertEqual(checks.full_security_status(code, raw), "manual")

    def test_configured_checks_are_read_only_and_do_not_claim_proof_acceptance(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            assets = root / "assets"
            assets.mkdir()
            app = root / "Runner.app"
            app.mkdir()
            enrollment = root / "enrollment"
            enrollment.mkdir()
            helper = root / "gvproxy"
            helper.write_text("fixture")
            helper.chmod(0o700)
            pins = root / "pins.json"
            pins.write_text('{"runtime":"fixture"}')
            digest = hashlib.sha256(b'{"runtime":"fixture"}').hexdigest()
            code_hash = "a" * 64
            runner = {"app": str(app), "enrollment": str(enrollment), "app_id": "TEST.app",
                      "cdhashes": [code_hash], "gvproxy": str(helper), "extractor_image": "sha256:" + "b" * 64}
            (assets / "runner.json").write_text(json.dumps(runner))
            (assets / "manifest.json").write_text(json.dumps({
                "purpose": "openrsi.dsmack-runtime.v1", "features": ["harness-build-v2"], "runtime_sha256": digest}))
            for name in ("Image", "initramfs.cpio.gz", "rootfs.squashfs.verity",
                         "image-manifest.json", "policy.json", "metadata.json", "admission.json", "sha256sum.txt"):
                (assets / name).write_text("{}")
            (assets / "disk-templates.json").write_text(json.dumps({"templates": {
                "scratch": {"size_bytes": 16 * checks.GIB}, "result": {"size_bytes": checks.GIB}}}))
            (enrollment / "result.json").write_text(json.dumps({
                "status": "enrolled", "app_id": "TEST.app", "cdhash_full": code_hash}))
            for name in ("keyId.txt", "attestation.cbor", "clientData.bin"):
                (enrollment / name).write_text("PRIVATE_ENROLLMENT_BYTES")
            config = {"assets": str(assets), "state": str(root), "python": "/fixture/python",
                      "pins": str(pins), "enchantment": str(root)}
            mac = SimpleNamespace(config=lambda: config, workspace=root)
            calls = []

            def command(args):
                calls.append(args)
                if args[-1] == "hw.optional.arm64": return 0, b"1\n"
                if args[-1] == "hw.memsize": return 0, str(16 * checks.GIB).encode()
                if args[0].endswith("csrutil"): return 0, b"System Integrity Protection status: enabled.\n"
                if args[0].endswith("diskutil"): return 0, plistlib.dumps({"APFSVolumeGroupID": "a" * 8 + "-1111-2222-3333-" + "b" * 12})
                if args[0].endswith("bputil"): return 1, b"The tool requires running as root\n"
                if args[0] == "/fixture/python": return 0, b"3.14\n50.0.0\n"
                if args[1] == "info": return 0, b"linux aarch64\n"
                if args[1] == "image": return 0, b"arm64\n"
                if args[1] == "--verify": return 0, b""
                if args[1] == "-d": return 0, b"CandidateCDHashFull sha256=" + code_hash.encode()
                raise AssertionError(args)

            files_before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            with patch.object(checks, "command", side_effect=command), \
                 patch.object(checks.platform, "system", return_value="Darwin"), \
                 patch.object(checks.platform, "mac_ver", return_value=("27.0", (), "")), \
                 patch.object(checks.shutil, "which", side_effect=lambda name: "/fixture/" + name), \
                 patch.object(checks.shutil, "disk_usage", return_value=SimpleNamespace(free=100 * checks.GIB)):
                report = checks.check(mac)
                by_id = {c["id"]: c for c in report["checks"]}
                self.assertEqual(len(by_id), 12)
                self.assertEqual(by_id["full-security"]["status"], "manual")
                self.assertTrue(all(c["status"] == "pass" for k, c in by_id.items() if k != "full-security"))
                self.assertIn("Echo 42", report["scope"])
                self.assertNotIn("PRIVATE_ENROLLMENT_BYTES", json.dumps(report))
                self.assertNotIn(str(enrollment), json.dumps(report))
                self.assertTrue(any(args[:2] == ["/usr/bin/bputil", "-d"] for args in calls))
                self.assertFalse(any("sudo" in args or "run" in args or "enroll" in args for args in calls))
                pins.write_text('{"runtime":"changed"}')
                self.assertEqual(next(c for c in checks.check(mac)["checks"] if c["id"] == "vm")["status"], "fail")
                pins.write_bytes(files_before[str(pins)])
            self.assertEqual(files_before, {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()})

    def test_missing_setup_and_unavailable_commands_return_actionable_rows(self):
        mac = SimpleNamespace(config=lambda: {}, workspace=Path(tempfile.gettempdir()))
        with patch.object(checks, "command", return_value=(None, b"")), \
             patch.object(checks.platform, "system", return_value="Linux"), \
             patch.object(checks.shutil, "which", return_value=None):
            report = checks.check(mac)
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["hardware"]["status"], "fail")
        self.assertEqual(by_id["os"]["status"], "fail")
        self.assertEqual(by_id["sip"]["status"], "manual")
        self.assertEqual(by_id["full-security"]["status"], "manual")
        self.assertEqual(by_id["vm"]["status"], "fail")
        self.assertEqual(by_id["runner"]["status"], "fail")


if __name__ == "__main__":
    unittest.main()
