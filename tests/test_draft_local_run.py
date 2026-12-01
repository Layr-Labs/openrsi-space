"""Local experiments must not depend on the Mac app or expose credentials to harnesses."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

DASH = Path(__file__).resolve().parents[1] / "tools/local-dashboard"
sys.path.insert(0, str(DASH))
import draft_local_run as local
from problem_registry import ProblemRegistry


class LocalRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_no_model_needs_no_profile_account_or_mac_app(self):
        config = local.settings({"access": "none", "max_elapsed_ms": 9876000}, self.root / "absent")
        self.assertEqual(config["model"]["name"], "none")
        self.assertEqual(config["max_elapsed_ms"], 9876000)
        self.assertNotIn("credentials_file", config)

    def test_codex_is_independent_of_mac_profiles_and_validates_model_family(self):
        body = {"access": "codex", "model": {"name": "gpt-6.2-astra", "reasoning_effort": "high"},
                "max_cost_microusd": 4000000, "max_elapsed_ms": 1200000}
        config = local.settings(body, self.root / "absent")
        self.assertEqual(config["model"]["provider"], "openai-chatgpt")
        self.assertEqual(config["max_cost_microusd"], 4000000)
        with self.assertRaises(ValueError):
            local.settings({**body, "model": {"name": "claude-opus-5", "reasoning_effort": "high"}}, self.root)
        for invalid in (0, -1, float("nan"), True):
            with self.assertRaises(ValueError):
                local.settings({**body, "max_elapsed_ms": invalid}, self.root)

    def test_staging_drops_refresh_and_unrelated_credentials(self):
        path = self.root / "login.json"
        path.write_text(json.dumps({"tokens": {"access_token": "access", "account_id": "account",
                                             "refresh_token": "private-refresh"}, "other": "private-other"}))
        config = {"codex_auth_file": str(path), "model": {"provider": "openai-chatgpt"}}
        self.assertEqual(local.credential_document(config), {"tokens": {"access_token": "access", "account_id": "account"}})
        path.write_text(json.dumps({"OPENAI_API_KEY": "key", "ANTHROPIC_API_KEY": "unrelated"}))
        self.assertEqual(local.credential_document({"credentials_file": str(path), "model": {"provider": "openai"}}),
                         {"OPENAI_API_KEY": "key"})

    def test_gateway_uses_file_auth_model_allowlist_and_dollar_budget(self):
        env = local.gateway_environment({"model": {"provider": "openai-chatgpt", "name": "gpt-6.2-astra"},
                                        "max_cost_microusd": 4000000, "max_elapsed_ms": 1200000}, "test-run")
        self.assertEqual(env["DUNGENESS_CHATGPT_AUTH_FILE"], "/run/model-access.json")
        self.assertEqual(json.loads(env["DUNGENESS_ALLOWED_MODELS"]), [["openai-chatgpt", "gpt-6.2-astra"]])
        self.assertEqual(env["MAX_MODEL_USD"], "4.0")
        self.assertEqual(env["MAX_MODEL_TOKENS"], "")
        self.assertEqual(env["TESTBED_CAPTURE_PROMPTS"], "")
        self.assertNotIn("DUNGENESS_MAX_OUTPUT_TOKENS", env)
        self.assertFalse(any("API_KEY" in key or "ACCESS_TOKEN" in key for key in env))

    def test_real_draft_job_is_idempotent_and_has_no_mac_command(self):
        registry = ProblemRegistry(self.root / "state", self.root)
        source = self.root / "source"
        source.mkdir()
        (source / "definition.json").write_text('{"title":"Draft"}')
        project, _ = registry.register({"path": str(source)})
        scripts = registry.tools / "script"
        scripts.mkdir(parents=True)
        (scripts / "problem.py").touch()
        (scripts / "problem_check.py").touch()
        output = self.root / "checked"
        output.mkdir()
        (output / "report.json").write_text(json.dumps({
            "kind": "problem-check", "passed": True, "source_sha256": project["source_sha256"],
            "runtime": {"backend": "docker"}, "compatibility": {"passed": True}}))
        registry.record_check({"project_id": project["id"], "check_id": "e" * 32, "directory": str(output)})
        body = {"project_id": project["id"], "request_id": "f" * 32, "access": "codex",
                "model": {"name": "gpt-6.2-sol", "reasoning_effort": "medium"}, "max_cost_microusd": 4000000}
        with patch("problem_registry.jobs.start") as start:
            registry.start(body, "run")
            registry.start(body, "run")
        self.assertEqual(start.call_count, 1)
        command = start.call_args.args[1]
        self.assertIn(str(DASH / "draft_local_run.py"), command)
        self.assertNotIn("run-draft", command)
        config = json.loads(Path(command[command.index("--settings") + 1]).read_text())
        self.assertEqual(config["max_cost_microusd"], 4000000)
        self.assertNotIn("attestation", config)

    def test_gateway_receipts_survive_harness_failure_and_private_mounts_are_removed(self):
        config = local.settings({"access": "codex", "model": {"name": "gpt-6.2-astra", "reasoning_effort": "high"}}, self.root)
        actual = {"normalized_usd": 0.125, "budget_usd": None, "model_requests": 2, "model_tokens": 120}
        access = self.root / "private-access"
        access.mkdir(mode=0o700)
        for index, (summary, expected) in enumerate([
            (None, None), ("{", None), ("[]", None), ('{"usage":{}}', None),
            ('{"usage":{"normalized_usd":NaN}}', None),
            ('{"usage":{"model_usd":true}}', None), (json.dumps({"usage": actual}), actual),
        ]):
            with self.subTest(summary=summary):
                stage = self.root / str(index)
                stage.mkdir()
                author = Mock(CheckError=ValueError)
                author.json_read.return_value = {"execution": {"dockerfile": "Dockerfile", "entrypoint": ["run"]}}
                author.writable.side_effect = lambda path: path
                author.run_command.return_value = (0, "")
                engine = Mock(env={"limits": {"harness": {}}})
                engine.create.side_effect = ["gateway", "harness"]
                def fail(*args):
                    mounts = engine.create.call_args_list[0].args[2]
                    if summary is not None:
                        (mounts[1][0] / "summary.json").write_text(summary)
                    self.assertEqual(mounts[0][0].stat().st_mode & 0o777, 0o600)
                    self.assertEqual(mounts[0][0].parent.stat().st_mode & 0o777, 0o700)
                    raise ValueError("fixture harness failure")
                engine.command.side_effect = fail
                def run(_self): pass
                frozen = SimpleNamespace(build=lambda *args: "image", run=run.__get__(engine))
                runner = local.LocalHarness(author, config, stage / "evidence")
                with patch.dict(os.environ, {"OPENRSI_DASH_ACCESS_DIR": str(access)}), \
                        patch.object(local, "credential_document", return_value={"fixture": True}), \
                        patch("openrsi_space.integrations.dungeness.managed_runtime.resolve", return_value=stage):
                    with self.assertRaisesRegex(ValueError, "^fixture harness failure$"):
                        runner(frozen, stage, {"id": "p", "release": "r", "evaluator": {"candidate_path": "a"}},
                               {"path": "harness"}, stage)
                private = engine.create.call_args_list[0].args[2][0][0].parent
                self.assertEqual(private.parent, access)
                self.assertFalse(private.exists())
                self.assertEqual(runner.metadata["usage"], expected)
                author.docker.assert_any_call("rm", "-f", "gateway")

    def test_stopped_harness_candidate_is_evaluatable_and_container_is_removed(self):
        folder = self.root / "source"
        (folder / "harness").mkdir(parents=True)
        (folder / "harness/harness.json").write_text(json.dumps({"execution": {
            "dockerfile": "Dockerfile", "entrypoint": ["/run-harness"]}}))
        mounts, commands, logs = [], [], []
        def writable(path):
            path.mkdir(parents=True)
            return path
        def create(image, argv, volumes, workdir, limit, env, **kwargs):
            mounts.extend(volumes)
            self.assertEqual(kwargs["network"], "none")
            self.assertEqual(limit["timeout_seconds"], 1200)
            self.assertFalse(any("credential" in str(p) for p, _, _ in volumes))
            return "test-container"
        def command(argv, timeout):
            candidate = next(p for p, dest, _ in mounts if dest == "/workspace/repo") / "answer"
            candidate.mkdir()
            (candidate / "answer.txt").write_text("42\n")
            return 2, "Harness stopped early"
        def docker(*args, **kwargs):
            commands.append(args)
            return '{"ExitCode":2}' if args[0] == "inspect" else ""
        author = SimpleNamespace(json_read=lambda p: json.loads(p.read_text()), writable=writable,
            write_json=lambda p, value: p.write_text(json.dumps(value)),
            docker=docker, run_command=command, source_files=lambda p: {}, CheckError=ValueError)
        class Engine:
            env = {"limits": {"harness": {"timeout_seconds": 1, "memory_mib": 512, "cpus": 1}}}
            def run(self): pass
        engine = Engine()
        engine.create = create
        engine.command = lambda label, argv, timeout: command(argv, timeout)
        engine.log = lambda *args: logs.append(args)
        frozen = SimpleNamespace(build=lambda *args: "image", run=engine.run)
        runner = local.LocalHarness(author, local.settings({"access": "none"}, self.root), self.root)
        candidate, _, _ = runner(frozen, folder, {"id": "echo", "release": "v1",
                "evaluator": {"candidate_path": "answer"}}, {"path": "harness"}, self.root / "run")
        self.assertEqual((candidate / "answer.txt").read_text(), "42\n")
        self.assertEqual(runner.metadata["harness_exit_code"], 2)
        self.assertEqual(runner.metadata["usage"], {"model_usd": 0, "normalized_usd": 0, "model_requests": 0})
        self.assertIn(("rm", "-f", "test-container"), commands)
        self.assertIn(("stop", "--time", "1", "test-container"), commands)


if __name__ == "__main__":
    unittest.main()
