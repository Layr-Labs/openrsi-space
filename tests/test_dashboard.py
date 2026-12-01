"""Dashboard regression checks; no Docker, Keychain, model calls or real Mac VM."""
import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch


DASH = Path(__file__).resolve().parents[1] / "tools/local-dashboard"


class Socket:
    def __init__(self, request):
        self.input, self.output = io.BytesIO(request), bytearray()

    def makefile(self, *args, **kwargs):
        return self.input

    def sendall(self, data):
        self.output.extend(data)


class DashboardTest(unittest.TestCase):
    def test_complete_gpt_catalog_requires_matching_runtime(self):
        from mac_backend import MODEL_CHOICES
        expected = {"gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol", "gpt-6.1-terra",
                    "gpt-6-astra", "gpt-6-sol", "gpt-6-luna",
                    "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"}
        self.assertEqual({m["name"] for m in MODEL_CHOICES if m["family"] == "OpenAI"}, expected)
        assets = self.root / "assets"
        assets.mkdir()
        with patch.object(self.mod.mac, "config", return_value={"assets": str(assets)}):
            self.mod.write_json(assets / "manifest.json", {"features": ["model-catalog-20261118"]})
            before = {m["name"]: m for m in self.mod.mac.model_choices()}
            self.assertNotEqual(before["gpt-6.2-astra"].get("available"), False)
            for name in ("gpt-6.1-terra", "gpt-6-luna", "gpt-5.6-terra", "gpt-5.6-luna"):
                self.assertFalse(before[name]["available"])
            self.mod.write_json(assets / "manifest.json", {
                "features": ["model-catalog-20261118", "gpt-catalog-20261118-v2"]})
            after = {m["name"]: m for m in self.mod.mac.model_choices()}
            for name in expected:
                self.assertNotEqual(after[name].get("available"), False)
            # The attested run-input contract currently excludes reasoning=none,
            # even for upstream models that accept it.
            self.assertEqual(after["gpt-5.6-terra"]["efforts"], ["low", "medium", "high", "xhigh", "max"])
            self.assertNotIn("none", after["gpt-6.2-astra"]["efforts"])

    def test_problem_guides_apply_only_to_exact_legacy_snapshots(self):
        from problem_guides import with_guides
        package = json.loads((DASH / "problem-guides.json").read_text())["packages"][0]
        old = {k: package[k] for k in ("id", "release", "snapshot")}
        future = {**old, "release": "future"}
        replaced = {**old, "snapshot": "0" * 64}
        own = {**old, "authoring": {"schema_version": 1, "author_guidance": "Package rules."}}
        result = with_guides([old, future, replaced, own])
        self.assertEqual(result[0]["authoring"], package["authoring"])
        self.assertNotIn("authoring", result[1])
        self.assertNotIn("authoring", result[2])
        self.assertEqual(result[3], own)
        self.assertNotIn("authoring", old)

    def test_chart_metrics_are_problem_independent(self):
        self.assertEqual(self.mod.evaluation_metrics({
            "score": 3, "status": "ok", "metrics": {"accuracy": 0.8, "nodes": 37, "valid": True}
        }), {"accuracy": 0.8, "nodes": 37})
        self.assertEqual(self.mod.evaluation_metrics({
            "score": 42, "avg_toffoli": 21, "peak_qubits": 2, "sequence": 1, "duration_ms": 3
        }), {"avg_toffoli": 21, "peak_qubits": 2})
        self.assertEqual(self.mod.evaluation_metrics({"metrics": None, "flat_metric": 42}), {})
        self.assertEqual(self.mod.evaluation_metrics({
            "metrics": {"huge": 10**10000, "nan": float("nan"), "negative": -4}
        }), {"negative": -4})

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(os.environ, {
            "OPENRSI_WORKSPACE": str(self.root),
            "OPENRSI_DASH_STATE": str(self.root / "state"),
            "OPENRSI_DASH_ACCESS_DIR": str(self.root / "access"),
            "OPENRSI_MAC_CONFIG": str(self.root / "mac/config.json"),
            "OPENRSI_MAC_REQUESTS": str(self.root / "profiles")})
        environment.start()
        self.addCleanup(environment.stop)
        with patch.object(sys, "path", [str(DASH), *sys.path]):
            spec = importlib.util.spec_from_file_location("test_dashboard_server", DASH / "server.py")
            self.mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.mod)
        self.mod.write_json(self.mod.QUEUE_FILE, [])
        self.mod.write_json(self.mod.SETTINGS_FILE, {"paused": False, "max_concurrent": 1})

    def response(self, route, body=None, headers=None, method="POST"):
        raw = json.dumps(body or {}).encode()
        fields = {"Host": "127.0.0.1:8765", "Authorization": "Bearer test-token",
                  "Content-Type": "application/json", "Content-Length": str(len(raw)), **(headers or {})}
        socket = Socket((f"{method} {route} HTTP/1.0\r\n" +
                         "".join(f"{k}: {v}\r\n" for k, v in fields.items()) + "\r\n").encode() + raw)
        self.mod.H(socket, ("127.0.0.1", 1), SimpleNamespace(server_port=8765, api_token="test-token"))
        head, _, data = bytes(socket.output).partition(b"\r\n\r\n")
        return head, data

    def request(self, route, body=None, headers=None, method="POST"):
        head, data = self.response(route, body, headers, method)
        value = data.decode() if b"text/html" in head else json.loads(data)
        return int(head.split()[1]), value

    def item(self, state="queued"):
        return {"id": "job1", "harness": "demo", "budget": 1, "max_seconds": 300,
                "group": "test", "state": state}

    def test_new_models_need_the_selected_vm_catalog(self):
        assets = self.root / "assets"
        assets.mkdir()
        with patch.object(self.mod.mac, "config", return_value={"assets": str(assets)}):
            choices = {m["name"]: m for m in self.mod.mac.model_choices()}
            self.assertFalse(choices["gpt-6.2-sol"]["available"])
            self.assertNotIn("available", choices["gpt-6-astra"])
            self.mod.write_json(assets / "manifest.json", {"features": ["model-catalog-20261118"]})
            choices = {m["name"]: m for m in self.mod.mac.model_choices()}
            for name in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-sol", "claude-sonnet-5-5"):
                self.assertNotIn("available", choices[name])

    def test_local_chart_records_retain_problem_identity(self):
        for name, problem, identity in [
                ("one", {"id": "ecdsa.fail"}, {"release": "v3"}),
                ("two", {"id": "echo.42"}, {"release": "v1"}),
                ("old", {}, {})]:
            (self.root / f"local-{name}").mkdir()
            self.mod.write_json(self.root / f"local-{name}/run.json", {
                "id": f"local-{name}", "status": "completed",
                "problem": problem, "problem_identity": identity})
        with patch.object(self.mod, "LOCALS", [self.root]), \
                patch.object(self.mod, "group_map", return_value={}), \
                patch.object(self.mod, "live_processes", return_value=[]):
            records = {r["id"]: r for r in self.mod.run_records()}
        self.assertEqual((records["local-one"]["problem_id"], records["local-one"]["problem_release"]),
                         ("ecdsa.fail", "v3"))
        self.assertEqual((records["local-two"]["problem_id"], records["local-two"]["problem_release"]),
                         ("echo.42", "v1"))
        self.assertIsNone(records["local-old"]["problem_id"])
        self.assertIsNone(records["local-old"]["problem_release"])

    def test_yukon_login_requires_local_auth_and_never_changes_accounts_during_mac_work(self):
        with patch.object(self.mod.yukon_login, "start", return_value={"state": "pending"}) as start, \
                patch.object(self.mod.yukon_login, "disconnect", return_value={"state": "signed_out"}) as disconnect:
            for route in ("/api/yukon/login", "/api/yukon/disconnect"):
                self.assertEqual(self.request(route, headers={"Authorization": ""})[0], 401)
                self.assertEqual(self.request(route, headers={"Origin": "https://other.invalid"})[0], 403)
                self.assertEqual(self.request(route, {"token": "never-accept-browser-tokens"})[0], 400)
                for job in ({"active": True}, {"active": False, "state": "unknown", "reviewed": False}):
                    with patch.object(self.mod.mac, "job_records", return_value=[job]):
                        self.assertEqual(self.request(route)[0], 400)
            start.assert_not_called()
            disconnect.assert_not_called()
            self.assertEqual(self.request("/api/yukon/login"), (202, {"state": "pending"}))
            self.assertEqual(self.request("/api/yukon/disconnect"), (200, {"state": "signed_out"}))


    def test_manager_login_supplies_attested_credentials_without_rewriting_profiles(self):
        self.fake_mac()
        path = self.mod.mac.profiles_dir / "fixture.json"
        profile = self.mod.jobs.read(path)
        profile.pop("attestation")
        self.mod.jobs.write(path, profile)
        original = path.read_bytes()
        private = {"endpoint": self.mod.yukon_login.verifier, "token_file": "/private/manager/account.token"}
        with patch.object(self.mod.yukon_login, "status", return_value={"account": {"id": "user-a"}}), \
                patch.object(self.mod.yukon_login, "credentials", return_value=private) as credentials, \
                patch.object(self.mod.jobs, "start", return_value=SimpleNamespace(poll=lambda: None)) as start:
            self.assertTrue(self.mod.mac.profiles()[0]["attestation_ready"])
            code, result = self.request("/api/mac/launch", {
                "profile": "fixture", "run_mode": "attested", "request_id": "manager-login"})
            self.assertEqual(code, 202, result)
            credentials.assert_called_once()
            sent = start.call_args.kwargs["request"]["params"]
            self.assertEqual(sent["attestation"], private)
            self.assertEqual(sent["submission_mode"], "automatic")
            self.assertNotIn(private["token_file"], json.dumps(result))
            self.assertEqual(path.read_bytes(), original)


    def test_manager_login_preserves_custom_verifier_credentials(self):
        self.fake_mac()
        profile = self.mod.jobs.read(self.mod.mac.profiles_dir / "fixture.json")
        with patch.object(self.mod.yukon_login, "status", return_value={"account": {"id": "user-a"}}), \
                patch.object(self.mod.yukon_login, "credentials") as credentials, \
                patch.object(self.mod.jobs, "start", return_value=SimpleNamespace(poll=lambda: None)) as start:
            code, result = self.request("/api/mac/launch", {
                "profile": "fixture", "run_mode": "attested", "request_id": "custom-login"})
            self.assertEqual(code, 202, result)
            credentials.assert_not_called()
            self.assertEqual(start.call_args.kwargs["request"]["params"]["attestation"], profile["attestation"])


    def test_submit_refreshes_original_account_and_blocks_wrong_account(self):
        self.fake_mac()
        run_id = "a" * 32
        target = {"endpoint": self.mod.yukon_login.verifier, "token_file": "/private/original.token"}
        (self.root / "mac/runs" / run_id).mkdir(parents=True)
        self.mod.jobs.write(self.root / "mac/runs" / run_id / "submission-target.json", target)
        body = {"id": run_id, "review_sha256": "b" * 64, "request_id": "original-account"}
        with patch.object(self.mod.yukon_login, "refresh_for_submission",
                          side_effect=ValueError("Sign in to the original account")) as refresh, \
                patch.object(self.mod.jobs, "start") as start:
            code, value = self.request("/api/mac/submit", body)
            self.assertEqual(code, 400)
            self.assertIn("original account", value["error"])
            refresh.assert_called_once_with(target)
            start.assert_not_called()


    def test_component_location_endpoint_validates_access_and_blocks_conflicting_work(self):
        values = {"app": "/Applications/Core.app", "assets": "/runtime",
                  "extractor_image": "sha256:" + "a" * 64}
        with patch.object(self.mod.runtime_setup.paths, "start") as start, \
                patch.object(self.mod.runtime_setup, "status", return_value={"check": {"active": False}}), \
                patch.object(self.mod.runtime_update, "status", return_value={"active": False, "state": "idle"}), \
                patch.object(self.mod.runtime_download, "status", return_value={"active": False}):
            self.assertEqual(self.request("/api/mac/components", values, {"Authorization": ""})[0], 401)
            self.assertEqual(self.request("/api/mac/components", values, {"Origin": "https://other.invalid"})[0], 403)
            start.assert_not_called()
            self.assertEqual(self.request("/api/mac/components", values)[0], 202)
            start.assert_called_once_with(values)
            start.reset_mock()
            self.mod.mac.config_file.parent.mkdir(parents=True, exist_ok=True)
            self.mod.mac.config_file.write_text("{}")
            with patch.object(self.mod.runtime_update, "status", return_value={"active": False, "state": "ready"}):
                self.assertEqual(self.request("/api/mac/components", values)[0], 400)
            with patch.object(self.mod.runtime_download, "status", return_value={"active": True}):
                self.assertEqual(self.request("/api/mac/components", values)[0], 400)
            start.assert_not_called()
        with patch.object(self.mod.runtime_setup.paths, "status", return_value={"active": True}), \
                patch.object(self.mod.runtime_setup, "status", return_value={"check": {"active": False}}), \
                patch.object(self.mod.runtime_download, "status", return_value={"active": False}), \
                patch.object(self.mod.jobs, "start") as start:
            for route in ("/api/mac/runtime", "/api/mac/runtime-update", "/api/mac/launch"):
                self.assertEqual(self.request(route, {})[0], 400)
            start.assert_not_called()

    def harness_folder(self):
        folder = self.root / "My harness"
        folder.mkdir()
        (folder / "harness.json").write_text(json.dumps({
            "kind": "harness", "execution": {"interface": "openrsi-exec-v1",
                "dockerfile": "Dockerfile", "entrypoint": ["python3", "/opt/harness/agent.py"]}}))
        (folder / "Dockerfile").write_text("FROM scratch\n")
        return folder

    def test_register_harness_is_authenticated_idempotent_and_durable_without_running(self):
        folder = self.harness_folder()
        (folder / "private-file").write_text("DO_NOT_READ_OR_UPLOAD")
        body = {"name": "My harness", "path": str(folder)}
        with patch.object(self.mod.jobs, "start") as start, patch.object(self.mod.mac, "call") as host:
            self.assertEqual(self.request("/api/harnesses", body, {"Authorization": ""})[0], 401)
            self.assertEqual(self.request("/api/harnesses", body, {"Origin": "https://other.invalid"})[0], 403)
            code, registered = self.request("/api/harnesses", body)
            self.assertEqual(code, 201)
            self.assertTrue(registered["created"])
            identity = registered["harness_id"]
            self.assertEqual(registered["harness"]["id"], identity)
            self.assertEqual(registered["harness"]["path"], str(folder.resolve()))
            self.assertEqual(registered["dashboard_url"], f"http://127.0.0.1:8765/#harness-{identity}")
            code, repeated = self.request("/api/harnesses", body)
            self.assertEqual(code, 200)
            self.assertFalse(repeated["created"])
            self.assertEqual(repeated["harness"], registered["harness"])
            alias = self.root / "alias"
            alias.symlink_to(folder, target_is_directory=True)
            self.assertEqual(self.request("/api/harnesses", {**body, "path": str(alias)})[1]["harness_id"], identity)
            code, renamed = self.request("/api/harnesses", {**body, "name": "Renamed harness"})
            self.assertEqual(code, 200)
            self.assertEqual(renamed["harness_id"], identity)
            self.assertEqual(renamed["harness"]["name"], "Renamed harness")
            self.assertEqual(self.request("/api/harnesses", headers={"Authorization": ""}, method="GET")[0], 401)
            code, catalog = self.request("/api/harnesses", method="GET")
            self.assertEqual(code, 200)
            self.assertEqual(len(catalog["items"]), 1)
            self.assertNotIn("DO_NOT_READ_OR_UPLOAD", json.dumps(catalog))
            restarted = type(self.mod.registry)(self.mod.STATE)
            self.assertEqual(restarted.items(), catalog["items"])
            self.mod.LOCAL_ENABLED = False
            self.assertEqual(self.request("/api/state", method="GET")[1]["registered_harnesses"], catalog)
            start.assert_not_called()
            host.assert_not_called()
        self.assertEqual(self.mod.registry.path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.mod.mac.profiles_dir.exists())

    def test_register_harness_rejects_invalid_inputs_without_saving(self):
        folder = self.harness_folder()
        body = {"name": "My harness", "path": str(folder)}
        for bad in ({**body, "path": "relative/path"}, {**body, "name": " padded"},
                    {**body, "name": "bad\nname"}, {**body, "token": "not allowed"},
                    {**body, "path": str(folder / "Dockerfile")}, {**body, "path": str(self.root / "missing")}):
            self.assertEqual(self.request("/api/harnesses", bad)[0], 400)
        manifest_path = folder / "harness.json"
        original = json.loads(manifest_path.read_text())
        for changes in ({"dockerfile": "../outside"}, {"dockerfile": str(folder / "Dockerfile")},
                        {"interface": "wrong"}, {"entrypoint": []}):
            manifest_path.write_text(json.dumps({**original, "execution": {**original["execution"], **changes}}))
            self.assertEqual(self.request("/api/harnesses", body)[0], 400)
        manifest_path.write_text("{" + " " * 65536)
        self.assertEqual(self.request("/api/harnesses", body)[0], 400)
        manifest_path.write_text(json.dumps(original))
        (folder / "Dockerfile").unlink()
        outside = self.root / "outside"
        outside.write_text("FROM scratch\n")
        (folder / "Dockerfile").symlink_to(outside)
        self.assertEqual(self.request("/api/harnesses", body)[0], 400)
        self.assertFalse(self.mod.registry.path.exists())

    def test_harness_workspace_is_authenticated_retryable_and_does_not_register(self):
        body = {"name": "Research agent", "request_id": "a" * 32}
        with patch.object(self.mod.jobs, "start") as start:
            self.assertEqual(self.request("/api/harness-workspaces", body, {"Authorization": ""})[0], 401)
            self.assertEqual(self.request("/api/harness-workspaces", body, {"Origin": "https://other.invalid"})[0], 403)
            code, prepared = self.request("/api/harness-workspaces", body)
            self.assertEqual(code, 200)
            folder = Path(prepared["path"])
            folder.relative_to((self.root / "harness-dev").resolve())
            self.assertTrue(folder.is_dir())
            (folder / "existing.txt").write_text("keep")
            self.assertEqual(self.request("/api/harness-workspaces", body)[1], prepared)
            self.assertEqual((folder / "existing.txt").read_text(), "keep")
            self.assertEqual(Path(prepared["ready_path"]).parts[-1], "v1")
            self.assertFalse(Path(prepared["ready_path"]).exists())
            self.assertFalse(self.mod.registry.path.exists())
            for invalid in ({**body, "request_id": "../escape"}, {**body, "path": "/tmp/unrelated"}):
                self.assertEqual(self.request("/api/harness-workspaces", invalid)[0], 400)
            with patch.object(self.mod.sys, "platform", "darwin"), patch.object(self.mod.subprocess, "run") as reveal:
                self.assertEqual(self.request("/api/workspace/folder", {"path": str(folder)})[0], 200)
                reveal.assert_called_once_with(["open", "-R", str(folder)], check=True, timeout=10)
                reveal.reset_mock()
                self.assertEqual(self.request("/api/workspace/folder", {"path": str(self.root)})[0], 400)
                reveal.assert_not_called()
            start.assert_not_called()

    def test_harness_versions_keep_identity_old_paths_and_retry_without_changing_latest(self):
        import shutil
        folder = self.harness_folder()
        workspace = self.root / "development"
        workspace.mkdir()
        v2 = self.root / "snapshot-v2"
        shutil.copytree(folder, v2)
        body = {"name": "My harness", "path": str(folder), "version": "v1", "workspace_path": str(workspace)}
        code, first = self.request("/api/harnesses", body)
        self.assertEqual(code, 201)
        identity = first["harness_id"]
        newer = {**body, "harness_id": identity, "path": str(v2), "version": "v2"}
        code, second = self.request("/api/harnesses", newer)
        self.assertEqual(code, 200)
        self.assertEqual(second["harness_id"], identity)
        self.assertEqual(second["registered_version"]["version"], "v2")
        self.assertEqual(second["harness"]["path"], str(v2.resolve()))
        self.assertEqual([v["path"] for v in second["harness"]["versions"]], [str(folder.resolve()), str(v2.resolve())])
        self.assertEqual(self.request("/api/harnesses", newer)[1], second)
        retry_first = self.request("/api/harnesses", body)[1]
        self.assertEqual(retry_first["harness_id"], identity)
        self.assertEqual(retry_first["registered_version"]["version"], "v1")
        self.assertEqual(retry_first["harness"]["path"], str(v2.resolve()))
        saved = self.mod.registry.path.read_bytes()
        for invalid in ({**newer, "version": "v3"}, {**newer, "path": str(folder)},
                        {**newer, "harness_id": "f" * 32}, {**newer, "version": "broken"}):
            self.assertEqual(self.request("/api/harnesses", invalid)[0], 400)
            self.assertEqual(self.mod.registry.path.read_bytes(), saved)
        self.assertEqual(len(self.request("/api/harnesses", method="GET")[1]["items"]), 1)
        self.assertEqual(type(self.mod.registry)(self.mod.STATE).items()[0]["versions"],
                         second["harness"]["versions"])
        self.assertFalse(self.mod.mac.profiles_dir.exists())

    def test_legacy_harness_registry_migrates_without_rewriting_old_sources_or_ids(self):
        import shutil
        folder = self.harness_folder()
        identity = "c" * 32
        legacy = {"version": 1, "items": [{"id": identity, "name": "Legacy", "path": str(folder), "created_at": 1}]}
        self.mod.registry.path.write_text(json.dumps(legacy))
        old_bytes = self.mod.registry.path.read_bytes()
        self.assertEqual(self.mod.registry.items()[0]["versions"][0]["version"], "v1")
        self.assertEqual(self.mod.registry.path.read_bytes(), old_bytes)
        v2 = self.root / "v2"
        shutil.copytree(folder, v2)
        result = self.request("/api/harnesses", {"name": "Legacy", "path": str(v2), "harness_id": identity})[1]
        self.assertEqual(result["registered_version"]["version"], "v2")
        self.assertEqual(result["harness"]["versions"][0]["path"], str(folder))
        other = self.root / "other"
        shutil.copytree(folder, other)
        second = self.request("/api/harnesses", {"name": "Other", "path": str(other)})[1]
        self.assertEqual(self.request("/api/harnesses", {
            "name": "Other", "path": str(v2), "version": "v2", "harness_id": second["harness_id"]})[0], 400)

    def test_register_harness_does_not_overwrite_corrupt_registry(self):
        folder = self.harness_folder()
        self.mod.registry.path.write_text("broken registry")
        self.assertEqual(self.request("/api/harnesses", {"name": "My harness", "path": str(folder)})[0], 400)
        self.assertEqual(self.request("/api/harnesses", method="GET")[0], 500)
        self.assertEqual(self.mod.registry.path.read_text(), "broken registry")

    def test_quickstart_checks_are_authenticated_on_demand_and_serialized(self):
        report = {"checked_at": 1, "checks": [], "scope": "fixture"}
        with patch.object(self.mod, "check_mac", return_value=report) as check:
            self.assertEqual(self.request("/api/mac/checks", headers={"Authorization": ""}, method="GET")[0], 401)
            check.assert_not_called()
            self.assertEqual(self.request("/api/mac/checks", method="GET"), (200, report))
            check.assert_called_once_with(self.mod.mac)
            with self.mod.checks_lock:
                self.assertEqual(self.request("/api/mac/checks", method="GET")[0], 429)
            self.assertEqual(check.call_count, 1)

    def test_runtime_download_is_authenticated_fixed_and_on_demand(self):
        with patch.object(self.mod.runtime_download, "start", return_value={"state": "downloading"}) as start:
            self.assertEqual(self.request("/api/mac/runtime", headers={"Authorization": ""})[0], 401)
            self.assertEqual(self.request("/api/mac/runtime", headers={"Origin": "https://other.invalid"})[0], 403)
            self.assertEqual(self.request("/api/mac/runtime", method="GET")[1]["state"], "missing")
            self.assertEqual(self.request("/api/mac/runtime", {"url": "https://other.invalid"})[0], 400)
            start.assert_not_called()
            self.assertEqual(self.request("/api/mac/runtime"), (202, {"state": "downloading"}))
            start.assert_called_once()

    def test_runtime_update_authentication_and_import_are_separate_from_problem_sync(self):
        with patch.object(self.mod.runtime_update, "start", return_value={"state": "checking"}) as start, \
                patch.object(self.mod.mac, "start") as problem_job:
            self.assertEqual(self.request("/api/mac/runtime-update", headers={"Authorization": ""})[0], 401)
            self.assertEqual(self.request("/api/mac/runtime-update", headers={"Origin": "https://other.invalid"})[0], 403)
            self.assertEqual(self.request("/api/mac/runtime-update", method="GET")[0], 200)
            self.assertEqual(self.request("/api/mac/runtime-update", {"url": "https://other.invalid"})[0], 400)
            start.assert_not_called()
            self.assertEqual(self.request("/api/mac/runtime-update"), (202, {"state": "checking"}))
            start.assert_called_once_with(None)
            self.assertEqual(self.request("/api/mac/runtime-update", {"directory": "/IT/runtime"})[0], 202)
            self.assertEqual(start.call_args.args, ("/IT/runtime",))
            problem_job.assert_not_called()

    def test_runtime_checks_are_authenticated_and_do_not_start_downloads(self):
        with patch.object(self.mod.runtime_setup, "check") as check, \
                patch.object(self.mod.runtime_download, "start") as download, \
                patch.object(self.mod.runtime_update, "start") as update:
            self.assertEqual(self.request("/api/mac/runtime-check", headers={"Authorization": ""})[0], 401)
            self.assertEqual(self.request("/api/mac/runtime-check", {"url": "https://other.invalid"})[0], 400)
            self.assertEqual(self.request("/api/mac/runtime-check")[0], 202)
            check.assert_called_once_with(force=True)
            download.assert_not_called()
            update.assert_not_called()
        self.assertEqual(self.request("/api/mac/runtime-folder", {"path": "/arbitrary"})[0], 400)

    def test_http_rejects_foreign_origin_host_token_type_and_large_body(self):
        cases = [
            ({"Origin": "https://example.invalid"}, 403),
            ({"Origin": "null"}, 403),
            ({"Sec-Fetch-Site": "cross-site"}, 403),
            ({"Host": "attacker.invalid:8765"}, 403),
            ({"Authorization": ""}, 401),
            ({"Content-Type": "text/plain"}, 415),
            ({"Content-Length": "65537"}, 413),
            ({"Content-Length": "bad"}, 400),
        ]
        for headers, expected in cases:
            with self.subTest(headers=headers):
                code, _ = self.request("/api/settings", {"paused": True}, headers)
                self.assertEqual(code, expected)
                self.assertFalse(self.mod.settings()["paused"])
        code, _ = self.request("/api/settings", {"paused": True}, {"Origin": "http://127.0.0.1:8765"})
        self.assertEqual(code, 200)
        self.assertTrue(self.mod.settings()["paused"])
        self.assertEqual(self.request("/api/state", headers={"Authorization": ""}, method="GET")[0], 401)

    def test_new_browser_tab_receives_current_token_but_cross_site_reads_are_blocked(self):
        code, page = self.request("/", headers={"Authorization": ""}, method="GET")
        self.assertEqual(code, 200)
        self.assertIn('<meta name="dashboard-token" content="test-token">', page)
        for headers in ({"Origin": "https://example.invalid"},
                        {"Sec-Fetch-Site": "cross-site"},
                        {"Host": "attacker.invalid:8765"}):
            code, result = self.request("/", headers=headers, method="GET")
            self.assertEqual(code, 403)
            self.assertNotIn("test-token", json.dumps(result))
        self.assertEqual(self.request("/api/state", headers={"Authorization": ""}, method="GET")[0], 401)

    def test_yukon_webfonts_are_optional_and_same_origin(self):
        fonts = self.root / "fonts"
        fonts.mkdir()
        (fonts / "private.txt").write_text("workspace file")
        self.assertEqual(self.request("/fonts/private.txt", method="GET")[0], 404)
        _, page = self.request("/", method="GET")
        self.assertFalse('url("/fonts/' in page, "A fresh workspace should not request webfonts")

        for name in ("PPTelegraf-Variable.woff2", "ABCReproVariable.woff2"):
            path = "/fonts/" + name
            with self.subTest(name=name):
                self.assertEqual(self.request(path, method="GET")[0], 404)
                content = b"wOF2" + name.encode()
                (fonts / name).write_bytes(content)
                _, page = self.request("/", method="GET")
                self.assertTrue(f'url("{path}") format("woff2")' in page, f"Missing webfont source for {name}")
                head, response = self.response(path, method="GET")
                self.assertEqual(int(head.split()[1]), 200)
                self.assertIn(b"Content-Type: font/woff2", head)
                self.assertEqual(response, content)
                self.assertEqual(self.request(path, headers={"Sec-Fetch-Site": "cross-site"}, method="GET")[0], 403)

    def test_launch_retry_reuses_ids_and_conflicting_request_is_rejected(self):
        body = {"request_id": "retry-1", "harness": "demo", "budget": 1, "minutes": 5,
                "models": [{"name": self.mod.DEFAULT_MODEL, "effort": "high"}]}
        with patch.object(self.mod, "harnesses", return_value=[{"name": "demo"}]), \
             patch.object(self.mod, "model_choices", return_value=[self.mod.DEFAULT_MODEL]):
            first = self.request("/api/launch", body)
            second = self.request("/api/launch", body)
            conflict = self.request("/api/launch", {**body, "budget": 2})
        self.assertEqual(first, second)
        self.assertEqual(len(self.mod.queue()), 1)
        self.assertEqual(conflict[0], 409)

    def test_launch_error_saved_once_and_pauses_queue(self):
        self.mod.write_json(self.mod.QUEUE_FILE, [self.item()])
        with patch.object(self.mod, "live_processes", return_value=[]), \
             patch.object(self.mod, "token_minutes", return_value=999), \
             patch.object(self.mod, "launch", side_effect=FileNotFoundError("fixture client missing")) as launch:
            self.mod.scheduler_tick()
            self.mod.scheduler_tick()
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(self.mod.queue()[0]["state"], "failed")
        self.assertIn("fixture client missing", self.mod.queue()[0]["error"])
        self.assertTrue(self.mod.settings()["paused"])

    def test_restart_preserves_uncertainty_and_saved_outcomes(self):
        self.mod.write_json(self.mod.QUEUE_FILE, [self.item("launched")])
        self.mod.scheduler_tick()
        self.assertEqual(self.mod.queue()[0]["state"], "unknown")
        self.assertTrue(self.mod.settings()["paused"])
        directory = self.mod.STATE / "jobs/job1"
        directory.mkdir(parents=True)
        for state, code, elapsed in (("done", 0, 2), ("failed", 1, 900)):
            with self.subTest(state=state):
                self.mod.write_json(self.mod.QUEUE_FILE, [self.item("launched")])
                self.mod.write_json(self.mod.SETTINGS_FILE, {"paused": False})
                self.mod.jobs.write(directory / "outcome.json",
                                    {"state": state, "exit_code": code, "started_at": 0, "finished_at": elapsed})
                self.mod.scheduler_tick()
                self.assertEqual(self.mod.queue()[0]["state"], state)
                self.assertEqual(self.mod.settings()["paused"], code != 0)

    def test_unknown_can_be_reviewed_without_changing_it_to_success(self):
        self.mod.write_json(self.mod.QUEUE_FILE, [self.item("unknown")])
        self.request("/api/clear_failures", {})
        self.request("/api/settings", {"paused": False})
        self.mod.scheduler_tick()
        self.assertEqual(self.mod.queue()[0]["state"], "unknown-reviewed")
        self.assertFalse(self.mod.settings()["paused"])

    def test_foreign_workspace_process_cannot_be_stopped(self):
        def process(args, **kwargs):
            if args[0] == "ps":
                return SimpleNamespace(stdout="999 Fri Nov 13 12:00:00 2026 /fake/openrsi-space local run harness/demo\n")
            return SimpleNamespace(stdout="n/another/workspace/runlogs/test.log\n")
        with patch.object(self.mod.subprocess, "run", side_effect=process), patch.object(self.mod.os, "kill") as kill:
            ok, _ = self.mod.stop_run(999)
        self.assertFalse(ok)
        kill.assert_not_called()

    def test_run_paths_cannot_escape_workspace(self):
        for value in ("../elsewhere", "/tmp/run", ""):
            with self.assertRaises(ValueError):
                self.mod.run_dir(value)

    def test_mac_only_state_never_queries_keychain_or_docker(self):
        self.mod.LOCAL_ENABLED = False
        with patch.object(self.mod.subprocess, "run", side_effect=AssertionError("external process forbidden")):
            code, state = self.request("/api/state", method="GET")
            self.assertEqual(code, 200)
            self.assertFalse(state["local_enabled"])
            for route in ("launch", "pause", "pause_all", "stop"):
                self.assertEqual(self.request("/api/" + route, {"request_id": "a"})[0], 400)

    def evaluator_export(self, mismatched=False, direct=False):
        path = self.root / "evaluator.tar.gz"
        index_type = "application/vnd.oci.image.index.v1+json"
        manifest_type = "application/vnd.oci.image.manifest.v1+json"
        config_type = "application/vnd.oci.image.config.v1+json"
        with tarfile.open(path, "w:gz") as archive:
            def write(raw, name):
                member = tarfile.TarInfo(name)
                member.size = len(raw)
                archive.addfile(member, io.BytesIO(raw))

            def blob(media_type, payload, **fields):
                raw = json.dumps(payload).encode()
                digest = hashlib.sha256(raw).hexdigest()
                write(raw, f"blobs/sha256/{digest}")
                return {"mediaType": media_type, "digest": "sha256:" + digest, "size": len(raw), **fields}

            config = {"os": "linux", "architecture": "arm64", "config": {"Cmd": ["score"]}}
            signed = blob(config_type, config)
            selected = blob(config_type, {**config, "config": {}}) if mismatched else signed
            runnable = blob(manifest_type, {"mediaType": manifest_type, "schemaVersion": 2,
                "config": selected, "layers": []}, platform={"os": "linux", "architecture": "arm64"})
            provenance = blob(manifest_type, {"mediaType": manifest_type, "schemaVersion": 2,
                "config": {"mediaType": "application/vnd.oci.empty.v1+json"}, "layers": []},
                platform={"os": "unknown", "architecture": "unknown"}, annotations={
                    "vnd.docker.reference.type": "attestation-manifest",
                    "vnd.docker.reference.digest": runnable["digest"],
                })
            index = runnable if direct else blob(index_type, {"mediaType": index_type, "schemaVersion": 2,
                                                              "manifests": [runnable, provenance]})
            write(json.dumps({"mediaType": index_type, "schemaVersion": 2,
                              "manifests": [index]}).encode(), "index.json")
        return path, signed["digest"], index["digest"]

    def test_loaded_evaluator_uses_verified_index_when_config_is_not_addressable(self):
        from workspace_local import load_evaluator
        for direct in (False, True):
            with self.subTest(direct=direct):
                archive, config, index = self.evaluator_export(direct=direct)
                response = json.dumps([{"Id": index, "Os": "linux", "Architecture": "arm64", "Config": {}}])
                docker = Mock(side_effect=["arbitrary load output", RuntimeError("No such image"), response])
                delivery = SimpleNamespace(exported_image_id=Mock(return_value=config))
                author = SimpleNamespace(docker=docker, CheckError=RuntimeError)
                self.assertEqual(load_evaluator(author, delivery, archive, config), index)
                delivery.exported_image_id.assert_called_once_with(archive)
                self.assertEqual(docker.call_args_list, [call("load", "-i", str(archive), timeout=600),
                    call("image", "inspect", config), call("image", "inspect", index)])

    def test_loaded_evaluator_rejects_index_with_a_different_config(self):
        from workspace_local import load_evaluator
        archive, config, _ = self.evaluator_export(mismatched=True)
        docker = Mock(side_effect=["arbitrary load output", RuntimeError("No such image")])
        delivery = SimpleNamespace(exported_image_id=Mock(return_value=config))
        author = SimpleNamespace(docker=docker, CheckError=RuntimeError)
        with self.assertRaisesRegex(ValueError, "signed problem"):
            load_evaluator(author, delivery, archive, config)
        self.assertEqual(docker.call_args_list, [call("load", "-i", str(archive), timeout=600),
                                              call("image", "inspect", config)])

    def test_classic_evaluator_store_checks_the_loaded_configuration(self):
        from evaluator_image import load_evaluator
        archive = self.root / "evaluator.tar.gz"
        signed = "sha256:" + "a" * 64
        delivery = SimpleNamespace(exported_image_id=Mock(return_value=signed))
        for config in ({}, {"Volumes": {"/data": {}}}):
            with self.subTest(config=config):
                loaded = json.dumps([{"Id": signed, "Os": "linux", "Architecture": "arm64", "Config": config}])
                docker = Mock(side_effect=["", loaded])
                author = SimpleNamespace(docker=docker, CheckError=RuntimeError)
                if config:
                    with self.assertRaisesRegex(ValueError, "unsupported Docker configuration"):
                        load_evaluator(author, delivery, archive, signed)
                else:
                    self.assertEqual(load_evaluator(author, delivery, archive, signed), signed)
                self.assertEqual(docker.call_args_list, [
                    call("load", "-i", str(archive), timeout=600), call("image", "inspect", signed)])

    def test_default_workspace_is_stable_and_mac_config_honors_existing_state(self):
        with patch.dict(os.environ):
            os.environ.pop("OPENRSI_WORKSPACE", None)
            os.environ.pop("OPENRSI_MAC_CONFIG", None)
            with patch.object(Path, "home", return_value=self.root / "home"), \
                    patch.object(sys, "path", [str(DASH), *sys.path]):
                spec = importlib.util.spec_from_file_location("default_workspace_dashboard", DASH / "server.py")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            self.assertEqual(module.WS, (DASH.parents[1] / "local-data").resolve())
            self.assertEqual(module.mac.config_file, self.mod.STATE / "mac-config.json")
            legacy = self.root / ".openrsi/mac/config.json"
            legacy.parent.mkdir(parents=True)
            legacy.write_text("{}")
            self.assertEqual(type(module.mac)(self.root, self.mod.STATE).config_file, legacy)
            managed = self.mod.STATE / "mac-config.json"
            managed.write_text("{}")
            self.assertEqual(type(module.mac)(self.root, self.mod.STATE).config_file, managed)

    def test_storage_locations_explain_the_connected_run_history(self):
        self.fake_mac()
        self.mod.LOCAL_ENABLED = False
        code, state = self.request("/api/state", method="GET")
        self.assertEqual(code, 200)
        self.assertEqual(state["storage"]["workspace"], str(self.root.resolve()))
        self.assertEqual(state["storage"]["development"], str(self.root.resolve() / "harness-dev"))
        self.assertEqual(state["storage"]["harnesses"], str(self.root.resolve() / "harness"))
        self.assertEqual(state["storage"]["mac_runs"], str(self.root / "mac/runs"))

    def test_show_workspace_is_authenticated_and_reveals_only_the_configured_folder(self):
        with patch.object(self.mod.sys, "platform", "darwin"), \
                patch.object(self.mod.subprocess, "run") as reveal:
            self.assertEqual(self.request("/api/workspace/folder", headers={"Authorization": ""})[0], 401)
            self.assertEqual(self.request("/api/workspace/folder", headers={"Origin": "https://other.invalid"})[0], 403)
            self.assertEqual(self.request("/api/workspace/folder", {"path": "/elsewhere"})[0], 400)
            reveal.assert_not_called()
            self.assertEqual(self.request("/api/workspace/folder"), (200, {"ok": True}))
            reveal.assert_called_once_with(["open", "-R", str(self.mod.WS)], check=True, timeout=10)
        with patch.object(self.mod.sys, "platform", "linux"), \
                patch.object(self.mod.subprocess, "run") as reveal:
            self.assertEqual(self.request("/api/workspace/folder")[0], 400)
            reveal.assert_not_called()

    def test_starter_retry_is_authenticated_and_keeps_fixed_defaults(self):
        with patch.object(self.mod.bootstrap, "start", return_value={"state": "downloading"}) as start:
            self.assertEqual(self.request("/api/bootstrap", headers={"Authorization": ""})[0], 401)
            self.assertEqual(self.request("/api/bootstrap", {"url": "https://other.invalid"})[0], 400)
            start.assert_not_called()
            self.assertEqual(self.request("/api/bootstrap"), (202, {"state": "downloading"}))
            start.assert_called_once()

    def test_starters_are_visible_before_mac_runtime_setup(self):
        problems = [{"id": "echo.42", "release": "v1", "downloaded": True}]
        with patch.object(self.mod.bootstrap, "problems", return_value=problems):
            code, state = self.request("/api/mac/state", method="GET")
        self.assertEqual(code, 200)
        self.assertFalse(state["configured"])
        self.assertEqual(state["problems"], problems)
        self.assertEqual(state["runs"], [])
    def wait_job(self, process, directory):
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            self.fail("Fixture worker timed out.")
        return self.mod.jobs.read(directory / "outcome.json")

    def test_detached_worker_saves_exit_status_and_spawn_failure(self):
        for number, command, state in (
            (1, [sys.executable, "-c", "print('fixture')"], "done"),
            (2, [sys.executable, "-c", "raise SystemExit(7)"], "failed"),
            (3, [str(self.root / "missing-client")], "failed"),
        ):
            directory = self.root / f"job-{number}"
            process = self.mod.jobs.start(directory, command, self.root)
            outcome = self.wait_job(process, directory)
            self.assertEqual(outcome["state"], state)
            self.assertFalse(self.mod.jobs.active(directory))
        self.assertEqual(self.mod.jobs.read(self.root / "job-2/outcome.json")["exit_code"], 7)

    def fake_mac(self):
        root = self.root / "enchantment"
        (root / "runner").mkdir(parents=True)
        (root / "runner/host.py").write_text("""
import hashlib, json, pathlib, sys, time
m = json.load(sys.stdin)
assert m['version'] == 1
state = pathlib.Path(m['config']['state'])
op = m['operation']
with (state / 'calls.jsonl').open('a') as f: f.write(json.dumps(m) + '\\n')
if op == 'info': result = {'version': 1, 'requires_swift_frontend': False, 'features':['manual-submission-v1', 'sealed-results-v1', 'optional-token-budget-v1']}
elif op in ('problems', 'sync', 'pull'):
    if op == 'pull': (state / 'downloaded').touch()
    result = {'items': [{'id':'demo','release':'v1','title':'Fixture','downloaded':(state/'downloaded').exists()}]}
elif op == 'runs': result = {'runs': [json.loads(p.read_text()) for p in (state/'runs').glob('*/run.json')]}
elif op == 'run':
    time.sleep(.1)
    result = {'id':'a'*32,'status':'completed','official':False,'verification':'not_confirmed',
              'evaluation':{'status':'evaluated','score':{'score':42}},
              'private_fixture':'must not be exposed'}
    if m['params'].get('run_name'):
        result.update(run_name=m['params']['run_name'],
                      id=hashlib.sha256(m['params']['run_name'].encode()).hexdigest()[:32])
    if 'attestation' not in m['params']:
        result.pop('verification', None)
    elif m['params'].get('submission_mode') == 'automatic':
        result.update(verification='execution_verified', official=True, submission_available=True, result_locked=False)
    path = state/'runs'/result['id']; path.mkdir(parents=True, exist_ok=True)
    (path/'run.json').write_text(json.dumps(result))
elif op == 'cancel':
    result = {'id':m['params']['id'],'status':'cancelled'}
    (state/'runs'/result['id']/'run.json').write_text(json.dumps(result))
else: raise SystemExit(2)
print(json.dumps(result))
""")
        config = {"enchantment": str(root), "python": sys.executable, "state": str(self.root / "mac"),
                  "source": str(self.root / "source.json"), "assets": str(self.root / "assets")}
        self.mod.mac.config_file.parent.mkdir()
        self.mod.jobs.write(self.mod.mac.config_file, config)
        self.mod.mac.profiles_dir.mkdir()
        profile = {"harness": str(self.root / "harness"), "problem": "demo", "release": "v1",
                   "codex_auth_file": str(self.root / "NEVER_READ"),
                   "attestation": {"endpoint": "https://example.invalid", "token_file": "/NEVER_READ"}}
        self.mod.jobs.write(self.mod.mac.profiles_dir / "fixture.json", profile)

    def test_mac_sync_pull_run_and_retry_use_existing_host_protocol(self):
        self.fake_mac()
        for operation, body in (("sync", {}), ("pull", {"problem": "demo", "release": "v1"}),
                                ("run", {"profile": "fixture", "run_mode": "attested"})):
            body["request_id"] = "test-" + operation
            result = self.mod.mac.start(operation, body)
            job_id = result["job"]["id"]
            again = self.mod.mac.start(operation, body)
            self.assertEqual(again["job"]["id"], job_id)
            directory = self.mod.mac.jobs_dir / job_id
            process = self.mod.mac.processes.get(job_id)
            outcome = self.wait_job(process, directory) if process else self.mod.jobs.read(directory / "outcome.json")
            self.assertEqual(outcome["state"], "done",
                             (outcome, (directory / "error.log").read_text() if (directory / "error.log").exists() else ""))
            restarted = type(self.mod.mac)(self.root, self.mod.STATE)
            self.assertEqual(restarted.start(operation, body)["job"]["id"], job_id)
        state = self.mod.mac.state()
        self.assertEqual(state["runs"][0]["evaluation"]["score"]["score"], 42)
        self.assertFalse(state["runs"][0]["result_locked"])
        self.assertTrue(state["runs"][0]["official"])
        self.assertTrue(state["runs"][0]["attested"])
        self.assertTrue(next(j for j in state["jobs"] if j["operation"] == "run")["attested"])
        self.assertNotIn("private_fixture", state["runs"][0])
        self.assertNotIn("codex_auth_file", state["profiles"][0])
        self.assertNotIn("token_file", state["profiles"][0])
        self.mod.mac.cancel("a" * 32)
        calls = [json.loads(line) for line in (self.root / "mac/calls.jsonl").read_text().splitlines()]
        self.assertEqual(sum(c["operation"] == "run" for c in calls), 1)
        self.assertEqual(next(c for c in calls if c["operation"] == "run")["params"],
                         {**self.mod.jobs.read(self.mod.mac.profiles_dir / "fixture.json"),
                          "submission_mode": "automatic", "max_tokens": None})
        self.assertEqual(calls[-1]["params"], {"id": "a" * 32})
        with self.assertRaises(ValueError):
            self.mod.mac.cancel("../outside")

    def test_locked_run_does_not_project_evaluation_or_usage(self):
        self.fake_mac()
        run_id = "c" * 32
        (self.root / "mac/runs" / run_id).mkdir(parents=True)
        self.mod.jobs.write(self.root / "mac/runs" / run_id / "run.json", {
            "id": run_id, "status": "completed", "result_locked": True,
            "verification": "not_confirmed", "score": 777,
            "evaluation": {"status": "evaluated", "score": {"score": 777}},
            "research_evaluation": {"best_score": 666}, "usage": {"budget_usd": 1}})
        visible = self.mod.mac.state()["runs"][0]
        self.assertTrue(visible["result_locked"])
        for key in ("score", "evaluation", "research_evaluation", "usage"):
            self.assertNotIn(key, visible)

    def test_mac_run_mode_cannot_silently_change_verification(self):
        self.fake_mac()
        original = self.mod.jobs.read(self.mod.mac.profiles_dir / "fixture.json")
        local = {k: v for k, v in original.items() if k != "attestation"}
        self.mod.jobs.write(self.mod.mac.profiles_dir / "local.json", local)
        with patch.object(self.mod.jobs, "start") as start:
            for profile, mode in (("local", "attested"), ("fixture", "other")):
                status, result = self.request("/api/mac/launch", {
                    "profile": profile, "run_mode": mode, "request_id": "guard-" + mode})
                self.assertEqual(status, 400, result)
            # Also catch a saved profile losing verification after the browser read it.
            self.mod.jobs.write(self.mod.mac.profiles_dir / "fixture.json", local)
            status, result = self.request("/api/mac/launch", {
                "profile": "fixture", "run_mode": "attested", "request_id": "changed"})
            self.assertEqual(status, 400, result)
            start.assert_not_called()
        self.assertEqual(list(self.mod.mac.jobs_dir.glob("*")), [])

    def test_old_host_cannot_start_unsealed_attested_run(self):
        self.fake_mac()
        with patch.object(self.mod.mac, "call", return_value={"features": []}), \
                patch.object(self.mod.jobs, "start") as start:
            code, result = self.request("/api/mac/launch", {
                "profile": "fixture", "run_mode": "attested", "request_id": "old-host"})
            self.assertEqual(code, 400)
            self.assertIn("sealed results", result["error"])
            start.assert_not_called()

    def test_submission_review_and_submit_require_authentication_and_review_digest(self):
        self.fake_mac()
        run_id, digest = "a"*32, "b"*64
        with patch.object(self.mod.mac, "call", return_value={"id": run_id, "review_sha256": digest}) as call:
            route = "/api/mac/submission?id="+run_id
            self.assertEqual(self.request(route, headers={"Authorization": ""}, method="GET")[0], 401)
            self.assertEqual(self.request(route, headers={"Origin": "https://elsewhere.invalid"}, method="GET")[0], 403)
            call.assert_not_called()
            self.assertEqual(self.request(route, method="GET")[1]["review_sha256"], digest)
            call.assert_called_once_with("submission", {"id": run_id})
        body = {"id": run_id, "review_sha256": digest, "request_id": "submit-1"}
        with patch.object(self.mod.jobs, "start", return_value=SimpleNamespace(poll=lambda: None)) as start:
            self.assertEqual(self.request("/api/mac/submit", body, headers={"Authorization": ""})[0], 401)
            self.assertEqual(self.request("/api/mac/submit", {"id": run_id, "request_id": "no-review"})[0], 400)
            first = self.request("/api/mac/submit", body)
            again = self.request("/api/mac/submit", body)
            self.assertEqual(first, again)
            self.assertEqual(first[0], 202)
            start.assert_called_once()
            self.assertEqual(start.call_args.kwargs["request"]["params"],
                             {"id": run_id, "review_sha256": digest})

    def test_local_button_explicitly_chooses_local_without_changing_attested_profile(self):
        self.fake_mac()
        path = self.mod.mac.profiles_dir / "fixture.json"
        original = path.read_bytes()
        body = {"profile": "fixture", "run_mode": "local", "request_id": "explicit-local"}
        with patch.object(self.mod.jobs, "start", return_value=SimpleNamespace(poll=lambda: None)) as start:
            code, result = self.request("/api/mac/launch", body)
            self.assertEqual(code, 202, result)
            sent = start.call_args.kwargs["request"]["params"]
            self.assertNotIn("attestation", sent)
            self.assertFalse(result["job"]["attested"])
            self.assertEqual(sent, {**{k: v for k, v in json.loads(original).items() if k != "attestation"}, "max_tokens": None})
            self.assertEqual(path.read_bytes(), original)

    def test_mac_run_name_reaches_host_without_changing_saved_settings(self):
        self.fake_mac()
        path = self.mod.mac.profiles_dir / "fixture.json"
        original = path.read_bytes()
        body = {"profile": "fixture", "run_mode": "attested", "request_id": "named-run",
                "run_name": "Echo harness · Echo 42 v3 · offline · 5m"}
        with patch.object(self.mod.jobs, "start", return_value=SimpleNamespace(poll=lambda: None)) as start:
            for invalid in ("", " ", " leading", "trailing ", "line\nbreak", "a" * 121, "\u2028", 42, None):
                code, _ = self.request("/api/mac/launch", {**body, "run_name": invalid})
                self.assertEqual(code, 400)
            start.assert_not_called()
            code, result = self.request("/api/mac/launch", body)
            self.assertEqual(code, 202, result)
            self.assertEqual(result["job"]["body"]["run_name"], body["run_name"])
            sent = start.call_args.kwargs["request"]["params"]
            self.assertEqual(sent, {**json.loads(original), "run_name": body["run_name"], "submission_mode": "automatic", "max_tokens": None})
            code, retry = self.request("/api/mac/launch", body)
            self.assertEqual(code, 202, retry)
            self.assertEqual(retry["job"]["id"], result["job"]["id"])
            start.assert_called_once()
        self.assertEqual(path.read_bytes(), original)

    def test_selected_cost_and_agent_time_reach_local_and_attested_runs(self):
        self.fake_mac()
        path = self.mod.mac.profiles_dir / "fixture.json"
        original = path.read_bytes()
        with patch.object(self.mod.jobs, "start", return_value=SimpleNamespace(poll=lambda: None)) as start:
            for mode in ("local", "attested"):
                self.mod.mac.jobs_dir = self.root / ("limit-jobs-" + mode)
                code, result = self.request("/api/mac/launch", {
                    "profile": "fixture", "run_mode": mode, "request_id": "limits-" + mode,
                    "max_cost_microusd": 3750000, "max_elapsed_ms": 5400000})
                self.assertEqual(code, 202, result)
                params = start.call_args.kwargs["request"]["params"]
                self.assertEqual(params["max_cost_microusd"], 3750000)
                self.assertEqual(params["max_elapsed_ms"], 5400000)
                self.assertEqual("attestation" in params, mode == "attested")
        self.assertEqual(path.read_bytes(), original)

    def test_invalid_run_limits_fail_before_starting_a_job(self):
        self.fake_mac()
        body = {"profile": "fixture", "run_mode": "local", "request_id": "invalid-limits"}
        with patch.object(self.mod.jobs, "start") as start:
            for values in (
                {"max_elapsed_ms": 0}, {"max_elapsed_ms": 1001},
                {"max_elapsed_ms": 83801000}, {"max_elapsed_ms": True},
                {"max_elapsed_ms": "60000"}, {"max_elapsed_ms": 60000.0},
                {"max_cost_microusd": -1}, {"max_cost_microusd": 1000000001},
                {"max_cost_microusd": True}, {"max_cost_microusd": "100"},
                {"max_cost_microusd": None},
            ):
                with self.subTest(values=values):
                    self.assertEqual(self.request("/api/mac/launch", {**body, **values})[0], 400)
            start.assert_not_called()

    def test_mac_selected_problem_and_model_replace_settings_without_changing_credentials(self):
        self.fake_mac()
        path = self.mod.mac.profiles_dir / "fixture.json"
        original = self.mod.jobs.read(path)
        original.update(snapshot="a" * 64, model={"provider": "openai-chatgpt",
                        "name": "gpt-6-astra", "reasoning_effort": "high"})
        self.mod.jobs.write(path, original)
        body = {"profile": "fixture", "run_mode": "attested", "request_id": "selected",
                "problem": "echo.42", "release": "v1",
                "model": {"name": "gpt-6-sol", "reasoning_effort": "medium"}}
        catalog = {"features": ["manual-submission-v1", "sealed-results-v1", "optional-token-budget-v1"],
                   "items": [{"id": "echo.42", "release": "v1", "snapshot": "b"*64, "downloaded": True}]}
        with patch.object(self.mod.mac, "call", return_value=catalog), \
             patch.object(self.mod.jobs, "start", return_value=SimpleNamespace(poll=lambda: None)) as start:
            catalog["items"][0]["downloaded"] = False
            self.assertEqual(self.request("/api/mac/launch", body)[0], 400)
            catalog["items"][0]["downloaded"] = True
            for model in ({"name": "claude-opus-5-5", "reasoning_effort": "high"},
                          {"name": "gpt-6-astra", "reasoning_effort": "ultra"},
                          {**body["model"], "provider": "anthropic"}):
                self.assertEqual(self.request("/api/mac/launch", {**body, "model": model})[0], 400)
            start.assert_not_called()
            code, result = self.request("/api/mac/launch", body)
            self.assertEqual(code, 202, result)
            sent = start.call_args.kwargs["request"]["params"]
            self.assertNotIn("snapshot", sent)
            self.assertEqual((sent["problem"], sent["release"]), ("echo.42", "v1"))
            self.assertEqual(sent["model"], {"provider": "openai-chatgpt", **body["model"]})
            self.assertEqual(sent["attestation"], original["attestation"])
            self.assertEqual(sent["codex_auth_file"], original["codex_auth_file"])
        self.assertEqual(self.mod.jobs.read(path), original)

    def test_model_none_uses_offline_mode_without_credentials_or_profile_mutation(self):
        self.fake_mac()
        path = self.mod.mac.profiles_dir / "fixture.json"
        original = self.mod.jobs.read(path)
        original.update(offline=False, max_cost_microusd=1000000,
                        model={"provider": "openai", "name": "gpt-6-astra", "reasoning_effort": "medium"})
        self.mod.jobs.write(path, original)
        with patch.object(self.mod.jobs, "start", return_value=SimpleNamespace(poll=lambda: None)) as start:
            code, result = self.request("/api/mac/launch", {
                "profile": "fixture", "run_mode": "local", "model": None, "request_id": "no-model"})
            self.assertEqual(code, 202, result)
            params = start.call_args.kwargs["request"]["params"]
            self.assertTrue(params["offline"])
            self.assertNotIn("credentials_file", params)
            self.assertNotIn("codex_auth_file", params)
            # The host's signed input schema retains positive policy limits and
            # a placeholder model; offline execution has no actual model access.
            self.assertEqual(params["model"], original["model"])
            self.assertEqual(params["max_cost_microusd"], original["max_cost_microusd"])
        self.assertEqual(self.mod.jobs.read(path), original)

    def test_mac_repeats_have_names_group_and_idempotent_retry(self):
        self.fake_mac()
        original = self.mod.jobs.read(self.mod.mac.profiles_dir / "fixture.json")
        self.mod.jobs.write(self.mod.mac.profiles_dir / "local.json",
                            {k: v for k, v in original.items() if k != "attestation"})
        body = {"profile": "local", "run_mode": "local", "request_id": "repeat-test",
                "run_name": "Return 42", "repeat": 3, "group": "Echo check"}
        with patch.object(self.mod.jobs, "start") as start:
            for updates in ({"repeat": 0}, {"repeat": 25}, {"repeat": True}, {"repeat": 1.5},
                            {"group": ""}, {"group": "x\nx"}):
                self.assertEqual(self.request("/api/mac/launch", {**body, **updates})[0], 400)
            start.assert_not_called()
        result = self.mod.mac.start("run", body)
        job_id = result["job"]["id"]
        outcome = self.wait_job(self.mod.mac.processes[job_id], self.mod.mac.jobs_dir / job_id)
        self.assertEqual(outcome["state"], "done", outcome)
        self.assertEqual(outcome["completed_repeats"], 3)
        self.assertEqual(len(set(outcome["run_ids"])), 3)
        self.assertEqual(self.mod.mac.start("run", body)["job"]["id"], job_id)
        calls = [json.loads(line) for line in (self.root / "mac/calls.jsonl").read_text().splitlines()]
        self.assertEqual([c["params"]["run_name"] for c in calls if c["operation"] == "run"],
                         ["Return 42 [1/3]", "Return 42 [2/3]", "Return 42 [3/3]"])
        runs = self.mod.mac.state()["runs"]
        self.assertEqual(len(runs), 3)
        self.assertTrue(all(r["group_label"] == "Echo check" for r in runs))

    def test_attested_repeats_pass_automatic_submission_to_host(self):
        self.fake_mac()
        body = {"profile": "fixture", "run_mode": "attested", "request_id": "repeat-unconfirmed",
                "run_name": "Proof check", "repeat": 3, "group": "Proof checks"}
        result = self.mod.mac.start("run", body)
        job_id = result["job"]["id"]
        outcome = self.wait_job(self.mod.mac.processes[job_id], self.mod.mac.jobs_dir / job_id)
        self.assertEqual(outcome["state"], "done")
        self.assertEqual(outcome["completed_repeats"], 3)
        self.assertEqual(len(outcome["run_ids"]), 3)
        calls = [json.loads(line) for line in (self.root / "mac/calls.jsonl").read_text().splitlines()]
        self.assertEqual(sum(c["operation"] == "run" for c in calls), 3)
        self.assertFalse(any(c["operation"] == "submit" for c in calls))

    def test_attestation_readiness_reports_missing_configuration_without_exposing_token(self):
        self.fake_mac()
        path = self.mod.mac.profiles_dir / "fixture.json"
        profile = self.mod.jobs.read(path)
        self.assertFalse(self.mod.mac.profiles()[0]["attestation_ready"])
        token = self.root / "verifier-token"
        token.write_text("PRIVATE_TOKEN_DO_NOT_PROJECT")
        profile["attestation"]["token_file"] = str(token)
        self.mod.jobs.write(path, profile)
        projected = self.mod.mac.profiles()
        self.assertTrue(projected[0]["attestation_ready"])
        self.assertNotIn("PRIVATE_TOKEN_DO_NOT_PROJECT", json.dumps(projected))
        self.assertNotIn(str(token), json.dumps(projected))
        profile["attestation"]["endpoint"] = ""
        self.mod.jobs.write(path, profile)
        self.assertFalse(self.mod.mac.profiles()[0]["attestation_ready"])

    def test_attested_history_includes_failed_jobs_and_saved_challenges(self):
        self.fake_mac()
        for run_id in ("a" * 32, "b" * 32, "c" * 32):
            directory = self.root / "mac/runs" / run_id
            directory.mkdir(parents=True)
            self.mod.jobs.write(directory / "run.json", {"id": run_id, "status": "failed", "official": False})
        (self.root / "mac/runs" / ("b" * 32) / "verification-challenge.json").write_text("{}")
        directory = self.mod.mac.jobs_dir / "old-attested"
        directory.mkdir(parents=True)
        self.mod.jobs.write(directory / "meta.json", {
            "id": "old-attested", "operation": "run", "request_id": "old", "body": {"profile": "fixture"}})
        self.mod.jobs.write(directory / "job.json", {
            "request": {"params": {"attestation": {"token_file": "/KEEP_PRIVATE"}}}})
        self.mod.jobs.write(directory / "outcome.json", {"state": "failed", "run_id": "a" * 32})
        state = self.mod.mac.state()
        flags = {r["id"]: r["attested"] for r in state["runs"]}
        self.assertEqual(flags, {"a" * 32: True, "b" * 32: True, "c" * 32: False})
        self.assertTrue(state["jobs"][0]["attested"])
        self.assertNotIn("KEEP_PRIVATE", json.dumps(state))
        # Attribution survives profile edits and a manager restart.
        (self.mod.mac.profiles_dir / "fixture.json").unlink()
        restarted = type(self.mod.mac)(self.root, self.mod.STATE)
        self.assertTrue(restarted.job_records()[0]["attested"])

    def test_run_runtime_versions_remain_bound_to_saved_runs_after_upgrade(self):
        self.fake_mac()
        pins_path = self.root / "enchantment/runner/runtime-pins.json"
        pins = {"sources": {"dungeness": {"commit": "a" * 40}}}
        digest = hashlib.sha256(json.dumps(pins, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.mod.jobs.write(pins_path, pins)
        for run_id, attested in (("a" * 32, False), ("b" * 32, True)):
            directory = self.root / "mac/runs" / run_id
            directory.mkdir(parents=True)
            self.mod.jobs.write(directory / "run.json", {
                "id": run_id, "status": "completed", "official": attested,
                "inputs": {"runtime_sha256": digest}})
            self.mod.jobs.write(directory / "runtime-manifest.json", {
                "runtime_sha256": digest, "os_image_hash": "c" * 64,
                "version": 1, "private_fixture": "do not expose manifest extras"})
        state = self.mod.mac.state()
        for run in state["runs"]:
            self.assertEqual(run["runtime_metadata"], {
                "runtime_sha256": digest, "dungeness_commit": "a" * 40, "vm_image_hash": "c" * 64})
        self.assertNotIn("do not expose manifest extras", json.dumps(state))
        # A new installed runtime and manager process cannot relabel historical runs.
        self.mod.jobs.write(pins_path, {"sources": {"dungeness": {"commit": "d" * 40}}})
        restarted = type(self.mod.mac)(self.root, self.mod.STATE)
        for run in restarted.state()["runs"]:
            self.assertEqual(run["runtime_metadata"]["dungeness_commit"], "a" * 40)
            self.assertEqual(run["runtime_metadata"]["vm_image_hash"], "c" * 64)

    def test_missing_runtime_metadata_does_not_guess_from_installed_version(self):
        self.fake_mac()
        self.mod.jobs.write(self.root / "enchantment/runner/runtime-pins.json",
                            {"sources": {"dungeness": {"commit": "a" * 40}}})
        directory = self.root / "mac/runs" / ("a" * 32)
        directory.mkdir(parents=True)
        self.mod.jobs.write(directory / "run.json", {
            "id": "a" * 32, "status": "failed", "inputs": {"runtime_sha256": "b" * 64}})
        (directory / "runtime-manifest.json").write_text("invalid JSON")
        metadata = self.mod.mac.state()["runs"][0]["runtime_metadata"]
        self.assertEqual(metadata, {"runtime_sha256": "b" * 64,
                                    "dungeness_commit": None, "vm_image_hash": None})
        # Untrusted run IDs must not read manifests outside the run directory.
        self.assertIsNone(self.mod.mac.run_runtime_metadata(
            {"id": "../elsewhere"}, self.root / "mac", {})["vm_image_hash"])

    def test_mac_unknown_blocks_new_work_until_reviewed(self):
        self.fake_mac()
        directory = self.mod.mac.jobs_dir / "dead"
        directory.mkdir(parents=True)
        self.mod.jobs.write(directory / "meta.json", {"id": "dead", "operation": "run",
                                                    "request_id": "old", "body": {}})
        with self.assertRaisesRegex(ValueError, "unknown"):
            self.mod.mac.start("run", {"profile": "fixture", "request_id": "new"})
        self.mod.mac.review("dead")
        self.assertEqual(self.mod.mac.job_records()[0]["state"], "unknown")
        self.assertTrue(self.mod.mac.job_records()[0]["reviewed"])

    def test_concurrent_host_allows_another_run_but_preserves_exclusive_operations(self):
        self.fake_mac()
        active = {"id": "active", "operation": "run", "request_id": "active",
                  "body": {}, "active": True, "state": "running"}
        original_call = self.mod.mac.call
        def call(operation, params=None):
            if operation == "info":
                return {"features": ["concurrent-runs-v1", "sealed-results-v1", "optional-token-budget-v1"]}
            return original_call(operation, params)
        with patch.object(self.mod.mac, "call", side_effect=call), \
                patch.object(self.mod.mac, "job_records", return_value=[active]), \
                patch.object(self.mod.jobs, "start", return_value=SimpleNamespace(poll=lambda: None)) as start:
            # Return the freshly registered job as well when start() reads back.
            def started(*args, **kwargs):
                meta = self.mod.jobs.read(args[0] / "meta.json")
                active_new = {**meta, "active": True, "state": "running"}
                self.mod.mac.job_records.return_value = [active, active_new]
                return SimpleNamespace(poll=lambda: None)
            start.side_effect = started
            self.mod.mac.start("run", {"profile": "fixture", "run_mode": "local", "request_id": "parallel"})
            start.assert_called_once()
            with self.assertRaisesRegex(ValueError, "catalog"):
                self.mod.mac.start("sync", {"request_id": "sync-while-running"})
            self.mod.mac.job_records.return_value = [{**active, "operation": "pull"}]
            with self.assertRaisesRegex(ValueError, "catalog"):
                self.mod.mac.start("run", {"profile": "fixture", "run_mode": "local", "request_id": "during-pull"})


    def test_harness_failure_is_distinct_from_accepted_attestation(self):
        self.fake_mac()
        run_id = "e" * 32
        root = self.root / "mac/runs" / run_id
        trace = root / "exports/workspace/traces"
        trace.mkdir(parents=True)
        record = {"id": run_id, "status": "completed", "official": True,
                  "verification": "execution_verified", "result_locked": False,
                  "evaluation": {"status": "invalid"}}
        self.mod.jobs.write(root / "run.json", record)
        # Older records have no harness_exit in run.json.
        self.mod.jobs.write(root / "unlocked-report.json", {"harness_exit": 2})
        self.mod.jobs.write(trace / "recovery-stop.json", {
            "code": "model_token_reservation_rejected", "request_id": "safe-id",
            "run_action": "continue", "private_field": "never expose", "action": "<script>"})
        visible = self.mod.mac.state()["runs"][0]
        self.assertEqual(visible["harness_exit"], 2)
        self.assertEqual(visible["harness_error"]["code"], "model_token_reservation_rejected")
        self.assertNotIn("private_field", visible["harness_error"])
        self.assertNotIn("action", visible["harness_error"])
        self.assertEqual(visible["status"], "completed")
        self.assertEqual(visible["verification"], "execution_verified")
        self.assertEqual(visible["evaluation"]["status"], "invalid")
        self.mod.jobs.write(root / "run.json", {**record, "result_locked": True})
        visible = self.mod.mac.state()["runs"][0]
        for key in ("harness_exit", "harness_error", "evaluation"):
            self.assertNotIn(key, visible)
        # Pending older records may have no lock marker or local job/challenge.
        self.mod.jobs.write(root / "run.json", {
            "id": run_id, "status": "completed", "verification": "ready_to_submit"})
        visible = self.mod.mac.state()["runs"][0]
        self.assertTrue(visible["attested"])
        self.assertNotIn("harness_error", visible)
        self.assertNotIn("harness_exit", visible)

    def test_harness_diagnostics_are_never_read_before_acceptance(self):
        project = self.mod.mac.run_harness_metadata
        record = {"id": "e" * 32, "status": "completed",
                  "official": True, "verification": "execution_verified"}
        cases = [
            {**record, "result_locked": True},
            {**record, "verification": "ready_to_submit"},
            {**record, "verification": "not_confirmed", "result_locked": False},
            {**record, "official": False},
            {**record, "status": "running"},
            {**record, "id": "../elsewhere"},
        ]
        with patch.object(Path, "open", side_effect=AssertionError("No evidence reads before acceptance")):
            for item in cases:
                self.assertEqual(project(item, self.root, attested=True), {})

    def test_local_harness_diagnostics_handle_success_and_bounded_files(self):
        root = self.root / "runs" / ("e" * 32)
        trace = root / "exports/workspace/traces"
        trace.mkdir(parents=True)
        record = {"id": "e" * 32, "status": "completed"}
        project = self.mod.mac.run_harness_metadata
        self.mod.jobs.write(root / "report.json", {"harness_exit": 0})
        self.mod.jobs.write(trace / "recovery-stop.json", {"code": "stale_error"})
        self.assertEqual(project(record, self.root, attested=False), {"harness_exit": 0})
        self.mod.jobs.write(root / "report.json", {"harness_exit": 2})
        (trace / "recovery-stop.json").write_text('{"code":"' + "x" * 65536 + '"}')
        self.assertEqual(project(record, self.root, attested=False), {"harness_exit": 2})
        (root / "report.json").write_text("{")
        self.assertEqual(project(record, self.root, attested=False), {})


    def test_dashboard_drops_inherited_token_cap_without_rewriting_profile(self):
        self.fake_mac()
        profile = self.mod.mac.profiles_dir / "fixture.json"
        self.mod.jobs.write(profile, {**self.mod.jobs.read(profile), "max_tokens": 100000})
        original = profile.read_bytes()
        for mode in ("local", "attested"):
            result = self.mod.mac.start("run", {"profile": "fixture", "run_mode": mode,
                "request_id": "no-token-cap-" + mode, "max_cost_microusd": 4000000,
                "max_elapsed_ms": 1200000})
            directory = self.mod.mac.jobs_dir / result["job"]["id"]
            self.wait_job(self.mod.mac.processes[result["job"]["id"]], directory)
        requests = [json.loads(line) for line in (self.root / "mac/calls.jsonl").read_text().splitlines()]
        runs = [r["params"] for r in requests if r["operation"] == "run"]
        self.assertEqual(len(runs), 2)
        for params in runs:
            self.assertIsNone(params["max_tokens"])
            self.assertEqual(params["max_cost_microusd"], 4000000)
            self.assertEqual(params["max_elapsed_ms"], 1200000)
        self.assertEqual(profile.read_bytes(), original)

    def test_no_token_cap_requires_updated_host_before_starting(self):
        self.fake_mac()
        with patch.object(self.mod.mac, "call", return_value={"features": []}), \
                patch.object(self.mod.jobs, "start") as start:
            with self.assertRaisesRegex(ValueError, "Update the Mac host"):
                self.mod.mac.start("run", {"profile": "fixture", "run_mode": "local",
                                          "request_id": "old-host"})
            start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
