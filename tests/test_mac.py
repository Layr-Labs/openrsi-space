"""Mac command handoff, credential paths and installation without a Swift launcher."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from openrsi_space.cli import main
from openrsi_space.common import OpenRSIError
from openrsi_space.integrations import mac


class MacTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.state = self.root / "state"
        self.config = {"enchantment": str(self.root / "adapter checkout"), "python": sys.executable,
                       "state": str(self.state / "mac"), "source": str(self.root / "source.json"),
                       "assets": str(self.root / "assets"), "pins": str(self.root / "pins.json")}
        mac.save_config(self.state / "mac/config.json", self.config)

    def invoke(self, *args):
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            status = main(["--state", str(self.state), "mac", *args])
        return status, output.getvalue(), error.getvalue()

    def test_offline_settings_and_exact_budget(self):
        with patch.object(mac, "call", return_value=({"status": "completed", "official": False}, 0)) as call:
            result = self.invoke("run", str(self.root / "harness"), "--problem", "echo.42",
                                 "--offline", "--budget", "1.000001", "--max-seconds", "120",
                                 "--max-tokens", "10000", "--vcpus", "1", "--memory-mib", "8192")
        self.assertEqual(result[0], 0, result)
        params = call.call_args.args[2]
        self.assertEqual(params["max_cost_microusd"], 1000001)
        self.assertEqual(params["max_elapsed_ms"], 120000)
        self.assertEqual(params["resources"], {"vcpus": 1, "memory_mib": 8192})
        self.assertEqual(params["model"], {"provider": "openai", "name": "gpt-6-astra", "reasoning_effort": "high"})
        self.assertNotIn("credentials", params)

    def test_chatgpt_and_verifier_pass_only_file_paths_and_fail_unconfirmed(self):
        with patch.object(mac, "call", return_value=({"status": "completed", "official": False}, 0)) as call:
            result = self.invoke("run", str(self.root / "harness"), "--problem", "ecdsa.fail",
                                 "--codex-auth-file", str(self.root / "auth.json"),
                                 "--verifier-url", "https://example.test",
                                 "--verifier-token-file", str(self.root / "token"))
        self.assertEqual(result[0], 1)
        params = call.call_args.args[2]
        self.assertEqual(params["model"]["provider"], "openai-chatgpt")
        self.assertNotIn("credentials", params)
        self.assertEqual(params["attestation"]["token_file"], str((self.root / "token").resolve()))

    def test_incomplete_and_conflicting_settings_rejected_before_execution(self):
        request = self.root / "request.json"
        request.write_text('{"offline":true}')
        for tail in (["--budget", "NaN"], ["--budget", "0"], ["--budget", "0.0000001"],
                     ["--vcpus", "1"], ["--verifier-url", "https://example.test"],
                     ["--request", str(request)], ["--request", str(request), "--offline"]):
            with self.subTest(tail=tail), patch.object(mac, "call") as call:
                result = self.invoke("run", "harness", "--problem", "echo.42", *tail)
                self.assertNotEqual(result[0], 0)
                call.assert_not_called()

    def test_bad_decimal_is_argparse_error(self):
        with self.assertRaises(SystemExit) as raised, redirect_stderr(io.StringIO()):
            self.invoke("run", "harness", "--problem", "echo.42", "--budget", "abc")
        self.assertEqual(raised.exception.code, 2)

    def test_configuration_preserves_venv_interpreter_symlink(self):
        root = Path(self.config["enchantment"])
        (root / "runner").mkdir(parents=True)
        (root / "runner/runtime-pins.json").write_text("{}")
        Path(self.config["source"]).write_text("{}")
        Path(self.config["assets"]).mkdir()
        (Path(self.config["assets"]) / "manifest.json").write_text("{}")
        python = self.root / "venv-python"
        python.symlink_to(sys.executable)
        with patch.object(mac, "call", return_value=({"version": 1, "requires_swift_frontend": False}, 0)):
            status, _, error = self.invoke("configure", "--enchantment", str(root),
                "--assets", self.config["assets"], "--problem-source", self.config["source"], "--python", str(python))
        self.assertEqual(status, 0, error)
        saved = json.loads((self.state / "mac/config.json").read_text())
        self.assertEqual(saved["python"], str(python))
        self.assertEqual((self.state / "mac/config.json").stat().st_mode & 0o777, 0o600)

    def test_bridge_executes_python_api_with_json_stdin(self):
        root = Path(self.config["enchantment"])
        (root / "runner").mkdir(parents=True)
        (root / "runner/host.py").write_text(
            "import json,sys\nrequest=json.load(sys.stdin)\n"
            "assert len(sys.argv)==1\n"
            "assert request['version']==1 and request['operation']=='run'\n"
            "print(json.dumps({'status':'completed','path':request['params']['harness']}))\n")
        result, status = mac.call(self.config, "run", {"harness": "path with spaces"})
        self.assertEqual(status, 0)
        self.assertEqual(result["path"], "path with spaces")

    def test_names_forwarded_for_flags_and_request_and_old_host_blocks(self):
        names = {"harness_name": "Stock Codex Research", "run_name": "ECDSA $2 Memory Profile"}
        request = self.root / "request.json"
        request.write_text(json.dumps({"harness": "harness", "problem": "ecdsa.fail", **names}))
        for args in (("run", "harness", "--problem", "ecdsa.fail", "--harness-name", names["harness_name"],
                      "--run-name", names["run_name"]), ("run", "--request", str(request))):
            with patch.object(mac, "call", side_effect=[({"features": ["run-names-v1"]}, 0),
                                                       ({"status": "completed"}, 0)]) as call:
                self.assertEqual(self.invoke(*args)[0], 0)
                self.assertEqual(call.call_args_list[0].args[1], "info")
                self.assertEqual({k: call.call_args.args[2][k] for k in names}, names)
            with patch.object(mac, "call", return_value=({"version": 1}, 0)) as call:
                status, _, error = self.invoke(*args)
                self.assertNotEqual(status, 0)
                self.assertIn("Update the configured Enchantment", error)
                self.assertEqual(call.call_count, 1)
        with patch.object(mac, "call") as call:
            self.assertNotEqual(self.invoke("run", "--request", str(request), "--run-name", "override")[0], 0)
            call.assert_not_called()

    def test_missing_adapter_is_actionable(self):
        with self.assertRaisesRegex(OpenRSIError, "runner/host.py"):
            mac.call(self.config, "info")


if __name__ == "__main__":
    unittest.main()
