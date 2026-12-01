"""First-start defaults, without a Mac VM, model requests, or external downloads."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

DASH = Path(__file__).resolve().parents[1] / "tools/local-dashboard"
sys.path.insert(0, str(DASH))
import jobs
from harness_registry import HarnessRegistry
from mac_backend import Mac
from workspace_bootstrap import WorkspaceBootstrap
import workspace_bootstrap as bootstrap_module


class BootstrapTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for key in ("OPENRSI_MAC_CONFIG", "OPENRSI_MAC_REQUESTS"):
            os.environ.pop(key, None)
        self.state = self.root / "dashboard-state"
        self.mac = Mac(self.root, self.state)
        self.registry = HarnessRegistry(self.state)
        self.bootstrap = WorkspaceBootstrap(self.root, self.state, self.mac, self.registry)
        self.payloads = {}
        envelopes = []
        for name in ("echo.42", "ecdsa.fail"):
            payload = (name + "\n").encode()
            digest = hashlib.sha256(payload).hexdigest()
            value = {"id": name, "release": "v1", "title": name, "description": "fixture",
                     "archive": {"bytes": len(payload), "sha256": digest}}
            raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
            envelopes.append({"document": base64.b64encode(raw).decode(), "signature": "fixture"})
            self.payloads[digest] = payload
        self.defaults = {"version": 1, "source": {"url": "https://publisher.invalid/catalog.json",
                                                "public_key": "a" * 64},
                         "packages": envelopes}
        manifest = patch.object(bootstrap_module, "starters", return_value=self.defaults)
        manifest.start()
        self.addCleanup(manifest.stop)

    def opener(self, url, timeout):
        data = self.payloads[Path(url).stem]
        response = io.BytesIO(data)
        response.status = 200
        return response

    def test_first_start_seeds_downloads_and_restart_preserves_user_work(self):
        with patch.object(bootstrap_module.urllib.request.OpenerDirector, "open", side_effect=self.opener) as fetch:
            self.bootstrap.start()
            self.bootstrap.thread.join(5)
            self.assertEqual(self.bootstrap.status()["state"], "ready")
            self.assertEqual(fetch.call_count, 2)
            self.assertTrue(all(item["downloaded"] for item in self.bootstrap.problems()))
            self.assertEqual(list((self.root / "runs").iterdir()), [])
            for name in ("harness-dev", "harness", "runs", "problems"):
                self.assertTrue((self.root / name).is_dir())
            self.assertEqual(len(self.registry.items()), 3)
            harness = self.root / "harness/return-42/agent.py"
            harness.write_text("# User edits must survive startup.\n")
            profile_path = self.mac.profiles_dir / "return-42.json"
            profile = jobs.read(profile_path)
            profile["harness_name"] = "My custom name"
            jobs.write(profile_path, profile)
            run = self.root / "runs/user-run.json"
            run.write_text('{"keep": true}')
            restarted = WorkspaceBootstrap(self.root, self.state, self.mac, self.registry)
            restarted.start()
            restarted.thread.join(5)
            self.assertEqual(restarted.status()["state"], "ready")
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(harness.read_text(), "# User edits must survive startup.\n")
            self.assertEqual(jobs.read(profile_path), profile)
            self.assertEqual(run.read_text(), '{"keep": true}')
            self.assertEqual(len(self.registry.items()), 3)

    def test_invalid_download_never_becomes_installed_and_retry_succeeds(self):
        def invalid(url, timeout):
            result = io.BytesIO(b"bad")
            result.status = 200
            return result
        with patch.object(bootstrap_module.urllib.request.OpenerDirector, "open", side_effect=invalid):
            self.bootstrap.start()
            self.bootstrap.thread.join(5)
        self.assertEqual(self.bootstrap.status()["state"], "failed")
        self.assertFalse(any(p["downloaded"] for p in self.bootstrap.problems()))
        self.assertEqual(list((self.root / "problems").iterdir()), [])
        with patch.object(bootstrap_module.urllib.request.OpenerDirector, "open", side_effect=self.opener):
            self.bootstrap.start()
            self.bootstrap.thread.join(5)
        self.assertEqual(self.bootstrap.status()["state"], "ready")

    def test_custom_publisher_and_existing_catalog_are_preserved(self):
        self.state.mkdir()
        source = {"url": "https://custom.invalid/catalog.json", "public_key": "b" * 64}
        jobs.write(self.state / "problem-source.json", source)
        catalog = self.root / "catalog-packages.json"
        catalog.write_text("operator-owned catalog")
        with patch.object(bootstrap_module.urllib.request.OpenerDirector, "open") as fetch:
            self.bootstrap.start()
        self.assertEqual(self.bootstrap.status()["state"], "skipped")
        self.assertEqual(catalog.read_text(), "operator-owned catalog")
        self.assertEqual(jobs.read(self.state / "problem-source.json"), source)
        fetch.assert_not_called()

    def test_corrupt_catalog_is_not_replaced(self):
        catalog = self.root / "catalog-packages.json"
        catalog.write_text("broken")
        self.bootstrap.start()
        self.assertEqual(self.bootstrap.status()["state"], "failed")
        self.assertEqual(catalog.read_text(), "broken")

    def test_configured_host_gets_starters_in_its_actual_state(self):
        host = self.root / "host"
        (host / "runner").mkdir(parents=True)
        (host / "runner/host.py").touch()
        state = self.root / "existing-state"
        state.mkdir()
        (state / "runs").mkdir()
        (state / "runs/retained.json").write_text("{}")
        source = self.root / "source.json"
        jobs.write(source, self.defaults["source"])
        self.mac.config_file.parent.mkdir(parents=True)
        jobs.write(self.mac.config_file, {"enchantment": str(host), "state": str(state),
                   "source": str(source), "python": sys.executable, "assets": str(self.root / "assets")})
        with patch.object(bootstrap_module.urllib.request.OpenerDirector, "open", side_effect=self.opener):
            self.bootstrap.start()
            self.bootstrap.thread.join(5)
        self.assertEqual(self.bootstrap.target, state)
        self.assertTrue((state / "runs/retained.json").is_file())
        self.assertEqual(len(list((state / "problems").glob("*/package.tar"))), 2)
        self.assertEqual(list((self.root / "runs").iterdir()), [])


class StarterTrustTest(unittest.TestCase):
    def test_bundled_envelopes_are_pinned_and_retained(self):
        defaults = bootstrap_module.starters()
        self.assertEqual({bootstrap_module.document(e)[1]["id"] for e in defaults["packages"]},
                         {"echo.42", "ecdsa.fail"})
        self.assertTrue(all(set(e) == {"document", "signature"} for e in defaults["packages"]))
        with patch.object(Path, "read_bytes", return_value=b'{"packages":[]}'):
            with self.assertRaisesRegex(ValueError, "differs"):
                bootstrap_module.starters()


if __name__ == "__main__":
    unittest.main()
