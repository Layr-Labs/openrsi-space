"""Regression tests for OpenRSI integrations and runtime behavior."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from decimal import Decimal
import io
import json
import math
import os
from pathlib import Path
import re
import string
import sys
import tarfile
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from uuid import UUID

from hypothesis import given, settings, strategies as st
from hypothesis.configuration import set_hypothesis_home_dir
import yaml

from harness_fixture import create_harness, evaluation
from openrsi_space import journey
from openrsi_space.challenge.preparation import yaml_file
from openrsi_space.cli import build_parser
from openrsi_space.client import evaluations, model_preflight, transport
from openrsi_space.client.local_check import check_recorded_calls
from openrsi_space.client.transport import HTTPFailure, endpoint
from openrsi_space.common import OpenRSIError, read_json, snapshot_directory, write_json
from openrsi_space.compatibility import FUNDING_PROTOCOL
from openrsi_space.contracts.accounting import (
    LEGACY_VALIDITY,
    SCORING,
    VALIDITY,
    base_pricing_schedule,
    credits,
    model_prices,
    pricing_schedule,
)
from openrsi_space.contracts.local_evidence import validate_exchanges
from openrsi_space.contracts.model_equivalence import public_policy
from openrsi_space.contracts.model_registry import model_binding
from openrsi_space.contracts.results import PROTOCOL, digest, judge_input
from openrsi_space.harnesses import executable
from openrsi_space.integrations.dungeness import local, managed_runtime, runtime_contract
from openrsi_space.integrations.dungeness.diagnostics import summarize
from openrsi_space.integrations.yukon import authentication, receipts, submission
from openrsi_space.runtime import launch
from test_ecdsa_evaluator_usage_events import SERVERS, load_server
import test_local_check
import test_remote_api_keys_only


REGRESSION_EXAMPLE_SETTINGS = settings(derandomize=True, deadline=None, max_examples=50, database=None)
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def setUpModule():
    # Hypothesis caches constants and Unicode data even with the example database disabled.
    storage = tempfile.TemporaryDirectory(prefix="openrsi-hypothesis-")
    unittest.addModuleCleanup(storage.cleanup)
    set_hypothesis_home_dir(storage.name)
    unittest.addModuleCleanup(set_hypothesis_home_dir, None)


def documented_runtime_revision():
    compatibility = (REPOSITORY_ROOT / "docs/client-runtime-versions.md").read_text()
    match = re.search(r"^The current default is `([0-9a-f]{40})`\.$", compatibility, re.MULTILINE)
    if not match:
        raise AssertionError("The runtime compatibility guide must identify the tested default.")
    return match[1]


class RuntimeSetupAndAccountingTests(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(cache_suffix=st.binary(min_size=2, max_size=8).map(bytes.hex))
    def test_osp_001_managed_runtime_fetches_documented_deadline_release(self, cache_suffix):
        pin = documented_runtime_revision()
        fetched = []

        def git(root, command, *args):
            if command == "fetch":
                fetched.append(args[-1])
            if command == "checkout":
                (root / "dungeness").touch()
            return fetched[-1] if command == "rev-parse" else ""

        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary) / cache_suffix
            with (
                patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache)}),
                patch.object(managed_runtime, "_git", side_effect=git) as commands,
                redirect_stderr(io.StringIO()),
            ):
                target = managed_runtime.resolve()
                self.assertEqual(fetched, [pin])
                self.assertEqual(target, cache / "openrsi-space/runtimes/dungeness" / pin)
                commands.reset_mock()
                self.assertEqual(managed_runtime.resolve(), target)
                self.assertNotIn("fetch", [call.args[1] for call in commands.call_args_list])

    @REGRESSION_EXAMPLE_SETTINGS
    @given(outcomes=st.lists(st.sampled_from(("success", "provider_error", "unknown")),
                             min_size=1, max_size=6))
    def test_osp_002_rate_limit_release_and_settled_rejection_evidence(self, outcomes):
        self.assertEqual(managed_runtime.REVISION, documented_runtime_revision())
        model = {"provider": "anthropic", "name": "claude-sonnet-4-6"}
        identity = {"provider": model["provider"], "model": model["name"]}
        events = []
        for index, status in enumerate(outcomes):
            response = ({"content": "synthetic reply"} if status == "success"
                        else {"error": {"type": "rate_limit_error"}})
            for kind, payload in (
                ("model.request", {"request": {"messages": [{"role": "user", "content": "fixture"}]}}),
                ("model.response", {"response": response}),
                ("model.accounting", {"status": status, "accounting_method": "gateway",
                                      "total_tokens": {"success": 1, "provider_error": 0}.get(status),
                                      "normalized_usd": {"success": 0.001, "provider_error": 0}.get(status)}),
            ):
                events.append({"kind": kind, "request_id": f"call-{index}", "sequence": len(events),
                               "data": {**identity, **payload}})
        if "unknown" in outcomes or "success" not in outcomes:
            with self.assertRaises(OpenRSIError):
                validate_exchanges(events, [model])
        else:
            exchanges = validate_exchanges(events, [model])
            self.assertEqual([exchanges[f"call-{i}"]["model.accounting"]["status"]
                              for i in range(len(outcomes))], outcomes)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(uncached=st.integers(0, 300_000), read=st.integers(0, 300_000),
           write=st.integers(0, 300_000), output=st.integers(0, 100_000))
    def test_osp_005_cache_accounting_release_and_inclusive_input_totals(
        self, uncached, read, write, output,
    ):
        self.assertEqual(managed_runtime.REVISION, documented_runtime_revision())
        model = {"provider": "openrouter", "name": "fixture/model"}
        schedule = {"entries": [{"provider": model["provider"], "request_models": [model["name"]],
                                 "input_per_mtok": 2, "cached_read_per_mtok": 1,
                                 "cache_write_per_mtok": 3, "output_per_mtok": 4}]}
        usage = {"input_tokens": uncached + read + write, "cached_read_tokens": read,
                 "cache_write_tokens": write, "output_tokens": output}
        self.assertEqual(credits(usage, model, schedule),
                         Decimal(2 * uncached + read + 3 * write + 4 * output) / 1_000_000)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        target_name=st.text(alphabet=string.ascii_letters + string.digits + "-_", min_size=1, max_size=40),
        required=st.sets(st.sampled_from((
            "assigned-problem-service-v1", "bounded-model-admission-v1", "optional-model-token-limit-v1",
        )), min_size=1),
    )
    def test_osp_056_starter_and_runtime_guidance_link_to_openrsi_space(self, target_name, required):
        repository_url = "https://github.com/Layr-Labs/openrsi-space/"
        obsolete_repository = "Layr-Labs/catalyst"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / target_name
            target.mkdir()
            executable.create_starter(target)
            readme = (target / "README.md").read_text()
            self.assertIn(repository_url, readme)
            self.assertNotIn(obsolete_repository, readme)

            write_json(root / "runtime-contract.json", {
                "schema_version": 1, "runtime": "dungeness", "capabilities": [],
            })
            with self.assertRaises(OpenRSIError) as raised:
                runtime_contract.require_capabilities(root, *sorted(required))
            message = str(raised.exception)
            self.assertIn(repository_url, message)
            self.assertNotIn(obsolete_repository, message)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(data=st.data())
    def test_osp_060_locked_runtime_dependencies_match_the_manifest(self, data):
        project = tomllib.loads((REPOSITORY_ROOT / "pyproject.toml").read_text())["project"]
        packages = tomllib.loads((REPOSITORY_ROOT / "uv.lock").read_text())["package"]
        declaration = data.draw(st.sampled_from(project["dependencies"]), label="dependency")
        name, specifier = re.fullmatch(r"([\w.-]+)(.*)", declaration).groups()
        name = re.sub(r"[-_.]+", "-", name).lower()
        locked_project = next(package for package in packages if package["name"] == project["name"])
        self.assertIn(name, {item["name"] for item in locked_project["dependencies"]})
        self.assertIn({"name": name, "specifier": specifier}, locked_project["metadata"]["requires-dist"])
        versions = [package["version"] for package in packages if package["name"] == name]
        self.assertTrue(versions, f"Missing locked package for {declaration}")
        if specifier.startswith("=="):
            self.assertEqual(versions, [specifier[2:]])

    @REGRESSION_EXAMPLE_SETTINGS
    @given(actions=st.sampled_from((None, "false", "true")))
    def test_osp_061_local_fixtures_isolate_the_callers_actions_environment(self, actions):
        key = "GITHUB_ACTIONS"
        fixtures = (
            test_local_check.LocalCheckTests("test_decision_stays_local_and_retries_keep_request_id"),
            test_remote_api_keys_only.RemoteApiKeysOnlyTests("test_direct_client_rejects_subscription_before_network"),
        )
        temporary = Path(tempfile.gettempdir()).resolve()
        with patch.dict(os.environ), patch.object(tempfile, "tempdir", str(temporary)):
            if actions is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = actions
            for fixture in fixtures:
                result = fixture.run()
                failures = [trace for _, trace in result.errors + result.failures]
                self.assertTrue(result.wasSuccessful(), "\n".join(failures))
                self.assertEqual(os.environ.get(key), actions)

            if actions == "true":
                client = evaluations.RemoteClient.__new__(evaluations.RemoteClient)
                with (
                    patch.object(evaluations, "request_body") as body,
                    patch.object(evaluations.transport, "solver_fetch") as network,
                    self.assertRaisesRegex(OpenRSIError, "GitHub Actions"),
                ):
                    client.submit(Path("/unused"))
                body.assert_not_called()
                network.assert_not_called()


def _write_local_events(path, *events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event) + "\n" for event in events))


class LocalRunDiagnosticsTests(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        wrapper_exit=st.sampled_from((0, 1, 130)),
        terminal=st.sampled_from(("turn.failed", "turn.completed", "codex_failed", "codex_completed")),
        status=st.sampled_from(("ok", "invalid", "error")),
        score=st.one_of(
            st.integers(0, 10**16),
            st.floats(0, 10**16, allow_nan=False, allow_infinity=False),
            st.sampled_from((-1, True, float("nan"), float("inf"))),
        ),
        complete=st.booleans(),
    )
    def test_osp_016_final_verification_and_execution_are_independent(
        self, wrapper_exit, terminal, status, score, complete,
    ):
        failed = terminal in {"turn.failed", "codex_failed"}
        event = (
            {"event": "codex_finished", "exit_code": int(failed)}
            if terminal.startswith("codex") else {"type": terminal}
        )
        model = {"provider": "openai", "request_model": "gpt-5.6-sol"}
        pair = {"provider": model["provider"], "model": model["request_model"]}
        exchange = [
            ("model.request", {"request": {"messages": ["Read the task"]}}),
            ("model.response", {"response": {"content": "I will inspect the files"}}),
            ("model.accounting", {"status": "success", "accounting_method": "gateway",
                                  "total_tokens": 1, "normalized_usd": 0.01}),
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = root / "record.json"
            trial = root / "harbor/run/trial"
            write_json(record, {"data": {
                "status": "completed", "run_id": "local-test",
                "metric": {"name": "circuit_score"}, "model": model,
                "configuration": {"sources": {"agent": {"document": {}}}},
                "usage": {"model_requests": 1, "model_accounting_state": "settled"},
            }})
            write_json(trial / "agent/harness-outcome.json", {"exit_code": wrapper_exit})
            _write_local_events(trial / "agent/harness-output-0.txt", event)
            score_path = trial / "verifier/score.json"
            score_path.parent.mkdir()
            score_path.write_text(json.dumps({"status": status, "score": score}))
            _write_local_events(root / "usage/events.jsonl", *(
                {"run_id": "local-test", "request_id": "req", "sequence": index,
                 "kind": kind, "data": {**pair, **fields}}
                for index, (kind, fields) in enumerate(exchange if complete else exchange[:2])
            ))
            report = summarize(record)

        self.assertEqual(report["agent_execution"], {
            "wrapper_exit_code": wrapper_exit,
            "wrapper_status": "failed" if wrapper_exit else "completed",
            "last_client_status": "failed" if failed else "completed",
        })
        valid = status == "ok" and type(score) in (int, float) and math.isfinite(score) and score >= 0
        final_status = "valid" if valid else "invalid" if status == "invalid" else "unknown"
        self.assertEqual(report.get("final_verification", {}).get("status"), final_status)
        self.assertEqual(report["metrics"], {"circuit_score": score} if valid else {})
        self.assertEqual(report["local_evidence_precheck_passed"], complete)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        cross_device=st.booleans(),
        casing=st.sampled_from(("original", "lower", "upper")),
        detail=st.integers(0, 10**8),
    )
    def test_osp_019_cross_device_failure_has_specific_restore_guidance(self, cross_device, casing, detail):
        marker = "Invalid cross-device link" if cross_device else "Permission denied"
        if casing != "original":
            marker = getattr(marker, casing)()
        canary = f"synthetic-workspace-{detail}"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = root / "record.json"
            write_json(record, {"data": {"status": "failed"}})
            exception = root / "harbor/run/trial/exception.txt"
            exception.parent.mkdir(parents=True)
            exception.write_text(f"Filesystem error: {marker}, while saving {canary}\n")
            report = summarize(record)

        findings = {item["code"]: item["message"] for item in report["diagnostics"]}
        code = "workspace_cross_device_operation"
        self.assertEqual(code in findings, cross_device)
        if cross_device:
            self.assertIn("copy contents", findings[code])
            self.assertIn("do not rename the mount root", findings[code])
        self.assertNotIn(canary, json.dumps(report))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        wrapper_exit=st.sampled_from((0, 1, 130)),
        nested_failed=st.booleans(),
        count=st.integers(0, 30),
        score=st.one_of(st.none(), st.integers(0, 10**16)),
        http_status=st.integers(400, 599),
    )
    def test_osp_022_nested_outcome_keeps_best_observation_separate(
        self, wrapper_exit, nested_failed, count, score, http_status,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = root / "record.json"
            write_json(record, {"data": {"status": "completed", "metric": {"name": "circuit_score"}}})
            write_json(root / "usage/summary.json", {
                "evaluation": {"submissions_used": count, "best_score": score},
            })
            agent = root / "harbor/run/trial/agent"
            write_json(agent / "harness-outcome.json", {"exit_code": wrapper_exit})
            event = {"type": "result", "is_error": nested_failed}
            if nested_failed:
                event.update(terminal_reason="api_error", api_error_status=http_status)
            _write_local_events(agent / "harness-output-0.txt", event)
            report = summarize(record)

        self.assertEqual(report["agent_exit_code"], wrapper_exit)
        self.assertEqual(report["record_status"], "failed" if wrapper_exit else "completed")
        outcome = report.get("agent_reported_outcome", {})
        self.assertEqual(outcome.get("last_client_status"), "failed" if nested_failed else "completed")
        self.assertEqual(outcome.get("last_client_http_status"), http_status if nested_failed else None)
        codes = {item["code"] for item in report["diagnostics"]}
        self.assertEqual("nested_agent_failure" in codes, nested_failed)
        observation = report.get("candidate_evaluations", {})
        self.assertEqual(observation.get("evaluations"), count)
        self.assertEqual(observation.get("best_score"), score)
        expected = "no_valid_observed" if count else "not_evaluated"
        self.assertEqual(observation["status"], "valid_observed" if score is not None else expected)
        self.assertEqual(report["metrics"], {"circuit_score": score} if score is not None else {})
        self.assertEqual(report["final_verification"]["status"], "not_retained")

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        before_provider=st.booleans(),
        retryable=st.booleans(),
        amount=st.one_of(
            st.integers(0, 10**9),
            st.floats(0, 10**9, allow_nan=False, allow_infinity=False),
            st.sampled_from((-1, 10**9 + 1, True, "5")),
        ),
        count=st.integers(0, 3),
    )
    def test_osp_024_budget_rejection_distinguishes_wait_resize_and_unknown_usage(
        self, before_provider, retryable, amount, count,
    ):
        code = "model_reservation_exceeds_remaining_budget"
        usage = {"model_requests": count, "model_accounting_state": "pending"}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = root / "record.json"
            write_json(record, {"data": {"status": "completed", "usage": usage}})
            _write_local_events(root / "usage/events.jsonl", {
                "kind": "gateway.budget_rejected",
                "data": {"code": code, "upstream_request_sent": not before_provider,
                         "retryable": retryable, "available_usd": amount,
                         "required_reservation_usd": amount, "reason": "synthetic-private-reason"},
            })
            report = summarize(record)
            rejection = "unknown usage is not zero" if count else "no model requests were accounted"
            with self.assertRaisesRegex(ValueError, rejection):
                check_recorded_calls(record, {"usage": usage}, [])

        findings = {finding["code"]: finding for finding in report["diagnostics"]}
        self.assertEqual(code in findings, before_provider)
        if before_provider:
            finding = findings[code]
            self.assertIs(finding["retryable"], retryable)
            self.assertFalse(finding["upstream_request_sent"])
            self.assertIn("Wait for active calls" if retryable else "Reduce input", finding["message"])
            expected = amount if type(amount) in (int, float) and 0 <= amount <= 10**9 else None
            self.assertEqual(finding.get("available_usd"), expected)
            self.assertEqual(finding.get("required_reservation_usd"), expected)
        self.assertEqual("no_accounted_model_requests" in findings, count == 0)
        self.assertEqual("model_accounting_unsettled" in findings, count > 0)
        self.assertNotIn("model_cost_usd", report["usage"])
        self.assertNotIn("synthetic-private-reason", json.dumps(report))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        exit_code=st.integers(0, 3),
        record_status=st.sampled_from((None, "completed", "failed", "cancelled")),
    )
    def test_osp_028_zero_exit_needs_a_completed_runtime_record(self, exit_code, record_status):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            create_harness(root / "harness")
            record = root / "record.json"
            if record_status is not None:
                write_json(record, {"data": {"status": record_status}})
            metadata = {
                "id": "local-test", "runtime": str(root), "artifacts": str(root),
                "record_path": str(record), "build_id": "offline", "spec_path": str(root / "spec.yaml"),
            }
            parser, _ = build_parser()
            args = parser.parse_args(["local", "run", str(root / "harness"), "--local-only"])
            with (
                patch.object(managed_runtime, "resolve", return_value=root),
                patch.object(local, "prepare", return_value=metadata),
                patch.object(local.shutil, "which", return_value="offline"),
                patch.object(local, "credential_input", return_value={}),
                patch.object(local.executable, "inspect_build"),
                patch.object(local, "execute_process", return_value=exit_code),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                observed = local.run(args, root / "state")
            report = read_json(root / "run.json")

        expected = exit_code or int(record_status != "completed")
        self.assertEqual(observed, expected)
        self.assertEqual(report["exit_code"], expected)
        self.assertEqual(report["status"], "failed" if expected else "completed")
        self.assertEqual(report["runtime_exit_code"], exit_code)
        if record_status is not None:
            self.assertEqual(report["runtime_record_status"], record_status)
        elif not exit_code:
            self.assertIn("missing_run_record", [item["code"] for item in report["diagnostics"]])

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        cents=st.integers(1, 2000),
        model_tokens=st.integers(1, 500_000),
        effort=st.sampled_from(("low", "medium", "high")),
    )
    def test_osp_031_local_run_uses_bounded_requests_independent_of_run_budget(self, cents, model_tokens, effort):
        evaluation_config = evaluation()
        evaluation_config["max_model_credits"] = cents / 100
        evaluation_config["limits"]["max_model_tokens"] = model_tokens
        evaluation_config["model"]["reasoning_effort"] = effort
        assigned = {"task": "task:offline", "checkpoint": "checkpoint:offline", "candidate_paths": ["src"],
                    "problem_service": {}, "initialization": {"mode": "scaffold"}, "added_paths": []}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            harness = root / "harness"
            create_harness(harness)
            package, _ = snapshot_directory(harness, exclude=local.executable.SOURCE_EXCLUDES)
            runtime = root / "runtime"
            runtime.mkdir()
            (runtime / "dungeness").touch()
            pricing = root / "pricing.json"
            write_json(pricing, {"entries": [model_prices(evaluation_config["model"])]})
            with (
                patch.object(local, "git", return_value=""),
                patch.object(local, "require_problem_service_runtime"),
                patch("openrsi_space.integrations.dungeness.providers.require_model_providers"),
                patch.object(local.executable, "build", return_value={"id": "offline", "source_digest": package["version"]}),
                patch.object(local, "install_task", return_value=assigned),
                patch.object(local, "install_agent", return_value=("agent:offline", [])),
                redirect_stderr(io.StringIO()),
            ):
                metadata = local.prepare(root / "state", harness, runtime, evaluation_config, pricing_path=pricing)
            spec = yaml_file(metadata["spec_path"])

        self.assertEqual(spec["budget"], {"max_usd": cents / 100, "max_model_tokens": model_tokens})
        self.assertEqual(spec["model_access"]["models"][0]["defaults"]["reasoning_effort"], effort)
        self.assertIs(spec["model_access"].get("bounded_requests"), True)
        self.assertEqual(spec["model_access"].get("max_output_tokens"), 65536)
        self.assertTrue(math.isclose(spec["model_access"]["request_reservation_usd"], min(cents / 400, 1)))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        mode=st.sampled_from(("confirmed", "not-confirmed", "wrong-provider")),
        providers=st.sets(st.sampled_from(("openai", "anthropic")), max_size=2),
        disabled_flag=st.sampled_from((None, "", "0", "true", " 1")),
        token_suffix=st.integers(0, 10**9),
    )
    def test_osp_034_openrouter_inference_only_option_requires_operator_opt_in(self, mode, providers, disabled_flag, token_suffix):
        key = "TESTBED_OPENROUTER_INFERENCE_ONLY"
        if mode != "wrong-provider":
            providers.add("openrouter")
        flag = disabled_flag if mode == "not-confirmed" else "1"
        access = {provider: f"synthetic-token-{token_suffix}" for provider in providers}
        with patch.dict(os.environ):
            if flag is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = flag
            with local.temporary_environment(access) as (path, environment):
                values = dict(line.split("=", 1) for line in path.read_text().splitlines())
                self.assertNotIn(key, environment)

        expected = "1" if mode == "confirmed" else None
        self.assertEqual(values.get(key), expected)
        self.assertFalse(path.exists())
        self.assertEqual(access, {})


FABLE_VERSIONS = ("5", "5.1", "5.2")
CLAUDE_PINNED_ROUTES = (
    ("claude-subscription", "claude-opus-5", "anthropic/claude-opus-5"),
    ("openrouter", "anthropic/claude-opus-5", "anthropic/claude-opus-5"),
    ("claude-subscription", "claude-opus-5-5", "anthropic/claude-opus-5.5"),
    ("anthropic", "claude-opus-5-5", "anthropic/claude-opus-5.5"),
    ("openrouter", "anthropic/claude-opus-5.5", "anthropic/claude-opus-5.5"),
)


class ModelLaunchAndPricingTests(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        version=st.tuples(st.integers(1, 3), st.integers(0, 99), st.integers(0, 9)),
        toml=st.booleans(),
        probe=st.sampled_from(("matching", "different", "missing", "timeout", "nonzero")),
    )
    def test_osp_018_launcher_reports_the_agent_toolchain(self, version, toml, probe):
        expected = ".".join(map(str, version))
        different = f"{version[0]}.{version[1]}.{version[2] + 1}"
        observed = {"matching": expected, "different": different}.get(probe)
        result = SimpleNamespace(returncode=int(probe == "nonzero"),
                                 stdout=f"rustc {observed or expected} (test compiler)")
        if probe == "missing":
            result = FileNotFoundError()
        elif probe == "timeout":
            result = launch.subprocess.TimeoutExpired("rustc", 10)
        def run_command(command, **_):
            if command == ["solver"]:
                return SimpleNamespace(returncode=0)
            self.assertEqual(command, ["rustc", "--version"])
            if isinstance(result, Exception):
                raise result
            return result

        filename, contents = ("rust-toolchain.toml", f'[toolchain]\nchannel = "{expected}"\n') if toml else (
            "rust-toolchain", expected + "\n")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / filename).write_text(contents, encoding="utf-8")
            task, execution = root / "task.json", root / "execution.json"
            write_json(task, {"workspace": temporary, "instruction": "Research."})
            write_json(execution, {"entrypoint": ["solver"]})
            with (
                patch.object(launch.subprocess, "run", side_effect=run_command) as run,
                patch("builtins.print"),
            ):
                self.assertEqual(launch.launch(task, execution), 0)
                solver = run.call_args
                assigned = json.loads(Path(solver.kwargs["env"]["OPENRSI_TASK"]).read_text())
            self.assertEqual(assigned.get("local_toolchain"), {
                "tool": "rustc", "required_version": expected, "observed_version": observed,
                "status": "available" if probe == "matching" else "unavailable",
            })
            self.assertEqual(run.call_count, 2)
            compiler = run.call_args_list[0]
            self.assertEqual(compiler.kwargs["env"]["RUSTUP_TOOLCHAIN"], expected)
            self.assertEqual(compiler.kwargs["env"]["RUSTUP_AUTO_INSTALL"], "0")
            self.assertEqual(solver.args[0], ["solver"])
            self.assertEqual(json.loads(task.read_text()), {"workspace": temporary, "instruction": "Research."})
            if probe != "matching":
                self.assertIn("Use evaluate for compilation and scoring", assigned["instruction"])

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        now=st.integers(1_000_000, 2_000_000_000),
        quarters=st.one_of(st.none(), st.integers(-40, 14_400)),
        supplied=st.booleans(),
        earlier=st.integers(1, 60),
    )
    def test_osp_029_direct_launch_sets_deadline_and_preserves_injected_one(self, now, quarters, supplied, earlier):
        deadline = "DUNGENESS_AGENT_DEADLINE_EPOCH"
        timeout = "DUNGENESS_AGENT_TIMEOUT_SEC"
        injected = {deadline: str(now - earlier), timeout: str(earlier)} if supplied else {}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            task, execution = root / "task.json", root / "execution.json"
            document = {"workspace": temporary}
            if quarters is not None:
                document["remaining_seconds"] = quarters / 4
            write_json(task, document)
            write_json(execution, {"entrypoint": ["solver"]})
            with (
                patch.dict(os.environ, injected, clear=True),
                patch.object(launch.time, "time", return_value=float(now)),
                patch.object(launch.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run,
            ):
                self.assertEqual(launch.launch(task, execution), 0)
                environment = run.call_args.kwargs["env"]
        observed = {key: environment[key] for key in (deadline, timeout) if key in environment}
        if not supplied and quarters is not None:
            remaining = max(0, quarters) / 4
            self.assertEqual(observed, {deadline: str(now + remaining), timeout: str(int(remaining))})
        else:
            self.assertEqual(observed, injected)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        version=st.sampled_from(FABLE_VERSIONS),
        provider=st.sampled_from(("claude-subscription", "anthropic")),
        effort=st.sampled_from(("low", "medium", "high", "xhigh", "max")),
        unknown_minor=st.integers(3, 99),
    )
    def test_osp_046_exact_fable_route_qualifies_for_funded_verification(self, version, provider, effort, unknown_minor):
        local = {"provider": provider, "name": f"claude-fable-{version.replace('.', '-')}"}
        remote = {"provider": "openrouter", "name": f"anthropic/claude-fable-{version}"}
        policy = public_policy()
        matching = [group["remote"] for group in policy["equivalences"] if local in group["local"]]
        self.assertEqual(matching, [remote])
        funded = {"protocol": FUNDING_PROTOCOL, "enabled": True, "providers": ["openrouter"],
                  "model_selection": "solver", "local_evidence_models": policy}
        local = {**local, "reasoning_effort": effort}
        remote = {**remote, "reasoning_effort": effort}
        unknown = {**local, "name": f"claude-fable-5-{unknown_minor}"}
        schedule = pricing_schedule()
        with (
            patch.object(transport, "endpoint", return_value="https://offline.invalid"),
            patch.object(transport, "fetch", return_value=json.dumps(funded)) as fetch,
        ):
            self.assertEqual(model_preflight.check([local], schedule), [remote])
            self.assertEqual(model_binding([local]), model_binding([remote]))
            with self.assertRaisesRegex(OpenRSIError, "No supported remote equivalent"):
                model_preflight.check([unknown], schedule)
        fetch.assert_called_once_with("https://offline.invalid/public/funding-policy", None, limit=65536, timeout=10)
        for other in (candidate for candidate in FABLE_VERSIONS if candidate != version):
            self.assertNotEqual(model_binding([local]),
                                model_binding([{**remote, "name": f"anthropic/claude-fable-{other}"}]))
        changed_effort = "high" if effort == "low" else "low"
        self.assertNotEqual(model_binding([local]), model_binding([{**remote, "reasoning_effort": changed_effort}]))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(
        view=st.sampled_from(("local", "station", "overview", "harness", "remote")),
        allowance=st.sampled_from(("available", "paused", "missing")),
        spent_cents=st.integers(0, 99_999),
        remaining_cents=st.integers(0, 99_999),
        unused_cents=st.integers(0, 99_999),
    )
    def test_osp_047_account_allowance_is_visible_across_research_views(
        self, view, allowance, spent_cents, remaining_cents, unused_cents,
    ):
        origin, bearer = "https://offline.invalid", "fixture-account"
        identity = "f46fa5f6-b4b8-4c23-9711-baa08eb90023"
        spent, remaining = spent_cents / 100, remaining_cents / 100
        limit = (remaining_cents + unused_cents) / 100
        paused = allowance == "paused"
        funding = {"mode": "platform", "halted": paused,
                   "allowance": {"unit": "usd_equivalent", "window_seconds": 86400,
                                 "limit": limit, "remaining": remaining}}
        request = {"request_id": identity, "source": {"digest": "source"},
                   "evaluation": {"max_model_credits": 1_000}, "problem_set": [],
                   "judge": {"policies": {}}, "pricing": {}}
        live = {"protocol": PROTOCOL, "evaluation_id": identity, "request_id": identity,
                "source_digest": "source", "evaluation_config_digest": digest(request["evaluation"]),
                "problem_set_digest": digest([]), "policies_digest": digest({}), "pricing_digest": digest({}),
                "status": "running", "progress": {"usage": {"budget_usd": spent}}}

        def response(base, path, token):
            self.assertEqual((base, token), (origin, bearer))
            if path == f"/evaluations/{identity}":
                return json.dumps(live)
            self.assertEqual(path, "/funding")
            if allowance == "missing":
                raise OSError("offline fixture")
            return json.dumps(funding)

        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            local = state / "local/run-one/run.json"
            session = state / "remote/evaluations" / identity / "session.json"
            write_json(local, {"status": "failed", "usage": {"normalized_usd": spent},
                               "harness": {"id": "fixture-harness", "version": "a" * 64}})
            write_json(session, {"base": origin, "request": request})
            views = {"local": {"local_run": local}, "station": {"station": True}, "overview": {},
                     "harness": {"harness": "fixture-harness"}, "remote": {"evaluation": identity}}
            with (
                patch.object(transport, "endpoint", return_value=origin),
                patch.object(transport, "solver_token", return_value=bearer),
                patch.object(transport, "solver_fetch", side_effect=response) as fetch,
            ):
                result = journey.status(state, **views[view])
        expected = {"status": "unavailable"} if allowance == "missing" else {
            "status": "available", "limit": limit, "remaining": remaining, "halted": paused,
        }
        self.assertEqual(result.get("daily_allowance"), expected)
        self.assertEqual([call.args[1] for call in fetch.call_args_list],
                         ([f"/evaluations/{identity}"] if view == "remote" else []) + ["/funding"])
        self.assertEqual(result["card"].count("Account allowance"), 1)
        self.assertEqual("Remote funding paused" in result["card"], paused)
        self.assertNotIn(bearer, result["card"])
        if view == "local":
            self.assertEqual(result["execution"], "failed")
            self.assertEqual(result["usage"]["normalized_usd"], spent)
        elif view == "remote":
            self.assertEqual(result["execution"], "running")
            self.assertEqual(result["usage"]["budget_usd"], spent)
        else:
            self.assertEqual(result["availability"], "station")

    @REGRESSION_EXAMPLE_SETTINGS
    @given(route=st.sampled_from(CLAUDE_PINNED_ROUTES), unknown=st.integers(6, 99))
    def test_osp_054_advertised_claude_routes_have_pinned_prices(self, route, unknown):
        provider, name, canonical = route
        model = {"provider": provider, "name": name}
        pinned = base_pricing_schedule()
        resolved = pricing_schedule()
        entries = [entry for entry in pinned["entries"]
                   if entry["provider"] == provider and name in entry["request_models"]]
        self.assertEqual(len(entries), 1, f"expected one pinned pricing row for {provider}/{name}")
        self.assertEqual(model_prices(model, resolved), entries[0])
        self.assertEqual(entries[0]["upstream_id"], canonical)
        self.assertGreater(entries[0]["output_per_mtok"], 0)
        with self.assertRaisesRegex(OpenRSIError, "absent from the pinned credit pricing schedule"):
            model_prices({**model, "name": f"{name}-{unknown}"}, resolved)


EVALUATOR_NAMES = st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=8)
SOURCE_TEXT = st.text(max_size=24)
INVALID_SCORE = 1e18


def _candidate_archive(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, raw in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    return output.getvalue()


def _score_response(module, source):
    handler = object.__new__(module.Handler)
    handler.path = "/score"
    handler.headers = {"content-length": str(len(source))}
    handler.rfile = io.BytesIO(source)
    handler._reply = Mock()
    handler.do_POST()
    handler._reply.assert_called_once()
    return handler._reply.call_args.args


@contextmanager
def _evaluator(path, usage, scorer):
    with patch.dict(sys.modules, {"grade": Mock(INVALID_SCORE=INVALID_SCORE, score_candidate=scorer)}):
        module = load_server(path, "openrsi_evaluator_regression_fixture")
    with patch.object(module, "USAGE_DIR", usage):
        yield module


class CandidateScoringTests(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(files=st.dictionaries(EVALUATOR_NAMES, SOURCE_TEXT, min_size=1, max_size=4),
           score=st.integers(min_value=1, max_value=1000))
    def test_osp_008_retains_all_distinct_passing_candidates(self, files, score):
        candidates = [
            ({f"src/{name}.rs": text for name, text in files.items()}, score + 1, "ok"),
            ({"best.rs": "// ß"}, score, "ok"),
            ({"best.rs": "// ß"}, score, "ok"),
            ({"broken.rs": "// broken"}, INVALID_SCORE, "invalid"),
        ]
        with tempfile.TemporaryDirectory() as temporary:
            usage = Path(temporary)
            scorer = Mock(side_effect=[
                {"status": status, "score": result, "avg_toffoli": None, "peak_qubits": None}
                for _, result, status in candidates
            ])
            expected = {}
            with _evaluator(SERVERS[0], usage, scorer) as module, patch.object(module, "_record"):
                for candidate, _, status in candidates:
                    code, response = _score_response(module, _candidate_archive({
                        name: text.encode("utf-8") for name, text in candidate.items()
                    }))
                    self.assertEqual((code, response["status"]), (200, status))
                    if status == "ok":
                        expected[response["candidate_sha256"]] = candidate
            self.assertEqual(len(expected), 2)
            retained = {
                path.stem: json.loads(path.read_text(encoding="utf-8"))
                for path in (usage / "passing-candidates").glob("*.json")
            }
            self.assertEqual(len(retained), len(expected))
            for digest, candidate in expected.items():
                self.assertEqual(retained[digest]["candidate_sha256"], digest)
                self.assertEqual(retained[digest]["files"], candidate)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(success=st.booleans(), stdout=EVALUATOR_NAMES,
           stderr=st.one_of(st.just(""), EVALUATOR_NAMES),
           padding=st.integers(min_value=0, max_value=1600))
    def test_osp_026_failure_returns_bounded_checker_output(self, success, stdout, stderr, padding):
        stdout = "." * padding + stdout
        stderr = ":" * padding + stderr if stderr else ""
        status = "ok" if success else "invalid"
        score = 7 if success else INVALID_SCORE
        raw = b"fn candidate() {}"
        with tempfile.TemporaryDirectory() as temporary:
            for path, source in zip(SERVERS, (_candidate_archive({"mod.rs": raw}), raw)):
                scorer = Mock(return_value={
                    "status": status, "score": score, "avg_toffoli": None, "peak_qubits": None,
                    "stdout_tail": stdout, "stderr_tail": stderr,
                })
                with _evaluator(path, Path(temporary), scorer) as module, patch.object(module, "_record"):
                    code, response = _score_response(module, source)
                self.assertEqual((code, response["status"], response["score"]), (200, status, score))
                if success:
                    self.assertNotIn("detail", response)
                else:
                    detail = response.get("detail", "")
                    self.assertIn(stdout[-1000:], detail)
                    if stderr:
                        self.assertIn(stderr[-1000:], detail)
                    self.assertLessEqual(len(detail), 2020)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(marker=EVALUATOR_NAMES, model_requests=st.integers(min_value=0, max_value=100),
           microdollars=st.integers(min_value=0, max_value=1_000_000), success=st.booleans())
    def test_osp_045_evaluator_keeps_event_credential_in_trusted_transport(
        self, marker, model_requests, microdollars, success,
    ):
        token = f"synthetic-event-token-{marker}"
        counters = {"model_requests": model_requests, "normalized_usd": microdollars / 1_000_000}
        status = "ok" if success else "invalid"
        raw = b"fn candidate() {}"
        for path, source in zip(SERVERS, (_candidate_archive({"mod.rs": raw}), raw)):
            with tempfile.TemporaryDirectory() as temporary:
                usage = Path(temporary)
                usage.chmod(0o755)
                ledger = usage / "events.jsonl"
                ledger.touch(mode=0o644)
                (usage / ".event-token").write_text(token + "\n", encoding="utf-8")
                (usage / "summary.json").write_text(json.dumps({"usage": counters}), encoding="utf-8")
                scorer = Mock(return_value={
                    "status": status, "score": 14 if success else INVALID_SCORE,
                    "avg_toffoli": 7 if success else None, "peak_qubits": 2 if success else None,
                })
                with (
                    _evaluator(path, usage, scorer) as module,
                    patch.dict("os.environ", {"DUNGENESS_EVENT_URL": "https://offline.invalid/internal/events"}),
                    patch.object(module.urllib.request, "urlopen", side_effect=OSError("offline")) as send,
                ):
                    code, response = _score_response(module, source)
                self.assertEqual((code, response["status"]), (200, status))
                send.assert_called_once()
                request = send.call_args.args[0]
                self.assertEqual(request.get_header("X-dungeness-event-token"), token)
                self.assertNotIn(token.encode(), request.data)
                self.assertNotIn(token, json.dumps(response))
                lines = ledger.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), 1)
                self.assertNotIn(token, lines[0])
                event = json.loads(lines[0])
                self.assertEqual(event["kind"], "evaluation.completed")
                self.assertEqual(event["data"]["status"], status)
                self.assertEqual(event["data"]["submissions_used"], 1)
                self.assertEqual(event["usage"], counters)
                self.assertEqual(usage.stat().st_mode & 0o777, 0o700)
                self.assertEqual(ledger.stat().st_mode & 0o777, 0o600)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(name=EVALUATOR_NAMES, text=SOURCE_TEXT,
           kind=st.sampled_from(("candidate-not-rust", "candidate-not-utf8")))
    def test_osp_051_invalid_candidate_is_screened_before_scoring(self, name, text, kind):
        invalid_path = f"nested/{name}.txt" if kind == "candidate-not-rust" else f"nested/{name}.rs"
        valid_path = f"nested/{name}.rs"
        valid = {valid_path: text.encode("utf-8")}
        bad_content = b"synthetic candidate note" if kind == "candidate-not-rust" else b"\xff"
        expected = [{"path": invalid_path, "rule": kind, "line": 1}]
        with tempfile.TemporaryDirectory() as temporary:
            scorer = Mock(return_value={
                "status": "ok", "score": 5, "avg_toffoli": 5, "peak_qubits": 1,
            })
            with _evaluator(SERVERS[0], Path(temporary), scorer) as module, patch.object(module, "_record") as record:
                code, response = _score_response(module, _candidate_archive({**valid, invalid_path: bad_content}))
                self.assertEqual((code, response["status"]), (200, "screen_rejected"))
                self.assertEqual(response.get("screening_findings"), expected)
                self.assertEqual(record.call_args.args[0].get("screening_findings"), expected)
                self.assertIn("UTF-8 .rs files", response.get("detail", ""))
                self.assertNotIn("synthetic candidate note", json.dumps(response))
                scorer.assert_not_called()
                code, response = _score_response(module, _candidate_archive(valid))
                self.assertEqual((code, response["status"]), (200, "ok"))
                scorer.assert_called_once()

    @REGRESSION_EXAMPLE_SETTINGS
    @given(files=st.dictionaries(EVALUATOR_NAMES, SOURCE_TEXT, min_size=1, max_size=3),
           candidate=SOURCE_TEXT, timeout=st.integers(min_value=1, max_value=300))
    def test_osp_053_problem_smoke_preserves_trusted_and_writable_paths(self, files, candidate, timeout):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "candidate.rs").write_text(candidate, encoding="utf-8")
            manifest = root / "scaffold.json"
            readonly_files = {f"{name}.txt": f"trusted/{name}.txt" for name in files}
            manifest.write_text(json.dumps({"trusted_files": readonly_files}), encoding="utf-8")
            for name, text in files.items():
                (root / f"{name}.txt").write_text(text, encoding="utf-8")
            problem = {
                "id": "synthetic.problem", "title": "Synthetic problem", "candidate_paths": ["candidate.rs"],
                "dungeness": {"scaffold": "scaffolds/synthetic/scaffold.json"},
            }
            with (
                patch.object(executable, "inspect_build", return_value={"image_id": "fake", "source_digest": "a" * 64}),
                patch("openrsi_space.challenge.catalog.validate_workspace"),
                patch("openrsi_space.challenge.assets.asset_path", return_value=manifest),
                patch.object(executable, "docker_output", return_value="ok") as docker,
                patch.object(executable.subprocess, "run"),
            ):
                result = executable.smoke(root / "state", "build", workspace, problem=problem, timeout=timeout)
            folder = root / "state" / "smoke" / result["id"]
            task = json.loads((folder / "input" / "task.json").read_text(encoding="utf-8"))
            args = docker.call_args.args[0]
            mounts = [args[index + 1] for index, arg in enumerate(args) if arg == "--mount"]
            self.assertEqual(result["status"], "completed")
            self.assertEqual(task.get("readonly_workspace_paths"), list(readonly_files.values()))
            self.assertEqual(task["candidate_paths"], ["candidate.rs"])
            self.assertEqual(task["remaining_seconds"], timeout)
            self.assertIn(f"type=bind,source={folder / 'workspace'},target=/workspace/repo", mounts)
            for name, target in readonly_files.items():
                copied = folder / "workspace" / target
                self.assertIn(f"type=bind,source={copied},target=/workspace/repo/{target},readonly", mounts)
                self.assertEqual(copied.read_bytes(), files[Path(name).stem].encode("utf-8"))
                self.assertEqual(copied.stat().st_mode & 0o777, 0o444)
                self.assertFalse((workspace / target).exists())
            self.assertEqual((folder / "workspace" / "candidate.rs").read_bytes(), candidate.encode("utf-8"))


YUKON_UUIDS = st.uuids().map(str)
OFFLINE_VERIFIER = "https://offline.invalid"


def synthetic_receipt_response(body, judgment):
    return json.dumps({
        **body,
        "artifact": {"kind": "harness-source", "sha256": body["reference"]["source_digest"]},
        "judgment": judgment,
    })


class YukonVerificationTests(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(label=st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=20))
    def test_osp_009_benchmark_workflow_selects_production_verifier(self, label):
        workflow = yaml.safe_load((REPOSITORY_ROOT / ".github/workflows/benchmark.yml").read_text())
        job = workflow["jobs"]["benchmark"]
        steps = [step for step in job["steps"] if step.get("run") == "uv run --frozen openrsi-space yukon-run"]
        self.assertEqual(len(steps), 1)
        env = {"CATALYST_EVALUATOR_URL": f"https://{label}.invalid", **job["env"], **steps[0].get("env", {})}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(endpoint(), "https://verify.openrsi.space")

    @REGRESSION_EXAMPLE_SETTINGS
    @given(fields=st.sampled_from(((True, False), (False, True), (True, True))))
    def test_osp_010_production_baseline_retrieves_retained_evidence(self, fields):
        baseline = read_json(REPOSITORY_ROOT / "verification.json")
        manifest = read_json(REPOSITORY_ROOT / "benchmark.json")
        self.assertEqual(manifest["editablePaths"], ["submission/verification.json"])
        judge = judge_input(None)
        judge["fields"] = dict(zip(("scores", "validity"), fields))

        def retrieve(base, token, body):
            self.assertEqual(base, OFFLINE_VERIFIER)
            self.assertEqual(digest(body["reference"]),
                             "76b79c585ca300bfda339780ba082ae24a6b65cbf42a7cec61e16408a15548d5")
            self.assertEqual(body["judge"]["fields"], judge["fields"])
            return synthetic_receipt_response(body, {"scores": [10, 1], "valid": True})

        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"YUKON_EVALUATION": json.dumps(judge)}, clear=True),
            patch.object(authentication, "authentication", return_value=("synthetic-token", None)),
            patch.object(receipts, "endpoint", return_value=OFFLINE_VERIFIER),
            patch.object(receipts, "retrieve_with_binding_wait", side_effect=retrieve) as get,
            redirect_stdout(io.StringIO()),
        ):
            root = Path(temporary)
            write_json(root / "verification.json", baseline)
            write_json(root / "benchmark.json", manifest)
            result = receipts.check_receipt(root)
            self.assertFalse((root / "submission/verification.json").exists())
            self.assertEqual(result, read_json(root / manifest["scorePath"]))
            self.assertEqual("scores" in result, fields[0])
            self.assertEqual("valid" in result, fields[1])
            get.assert_called_once()

    @REGRESSION_EXAMPLE_SETTINGS
    @given(board=YUKON_UUIDS, job=YUKON_UUIDS, publication=YUKON_UUIDS, evaluation=YUKON_UUIDS,
           explicit=st.booleans(), case=st.sampled_from(("match", "mismatch", "retired")))
    def test_osp_021_submission_binds_only_the_requested_board(
        self, board, job, publication, evaluation, explicit, case,
    ):
        other_board = str(UUID(int=UUID(board).int ^ 1))
        selected = "layr-labs/catalyst" if case == "retired" else board
        returned = other_board if case == "mismatch" else board
        reference = {"evaluation_id": evaluation}
        response = SimpleNamespace(returncode=0, stdout=json.dumps({
            "job": {"id": job, "benchmarkId": returned, "submissionId": publication},
            "submission": {"id": publication, "benchmarkId": returned},
        }))
        result = {"job_id": job, "benchmark_id": returned, "submission_id": publication}
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {}, clear=True),
            patch.object(submission, "endpoint", return_value=OFFLINE_VERIFIER),
            patch.object(submission, "local_benchmark", return_value=other_board if explicit else selected),
            patch.object(submission, "check_receipt") as preview,
            patch.object(submission.subprocess, "run", return_value=response) as run,
            patch.object(submission, "bind_job", return_value=result) as bind,
        ):
            root = Path(temporary).resolve()
            write_json(root / "benchmark.json", {"editablePaths": ["submission/verification.json"]})
            write_json(root / "submission/verification.json", reference)
            note = root / "note.md"
            note.write_text("Synthetic submission note.")
            pending = root / ".openrsi/yukon/pending-submission.json"

            def submit():
                return submission.submit(root, note_file=note, model="synthetic", harness="fixture",
                                         no_dependencies=True, benchmark=selected if explicit else None)

            if case == "retired":
                with self.assertRaisesRegex(OpenRSIError, "retired benchmark board"):
                    submit()
                self.assertFalse(pending.exists())
                preview.assert_not_called()
                run.assert_not_called()
                bind.assert_not_called()
                return

            if case == "mismatch":
                for _ in range(2):
                    with self.assertRaisesRegex(OpenRSIError, "different benchmark"):
                        submit()
                    self.assertEqual(read_json(pending), {
                        "phase": "binding", "endpoint": OFFLINE_VERIFIER, "reference": reference,
                        "job_id": job, "benchmark_id": returned, "submission_id": publication,
                    })
                bind.assert_not_called()
            else:
                self.assertEqual(submit(), result)
                self.assertFalse(pending.exists())
                bind.assert_called_once_with(root, job, board, reference=reference)
            run.assert_called_once()
            preview.assert_called_once_with(root)

    @REGRESSION_EXAMPLE_SETTINGS
    @given(start=st.integers(min_value=0, max_value=10**6),
           failures=st.integers(min_value=1, max_value=8),
           case=st.sampled_from(("eventual", "expired", "nonbinding", "outside_ci")))
    def test_osp_039_workflow_waits_only_for_receipt_binding(self, start, failures, case):
        now = start

        def sleep(seconds):
            nonlocal now
            now += seconds

        budget = 2 * failures - (1 if case == "expired" else 0)
        status = 503 if case == "nonbinding" else 403
        body = {"reference": {"evaluation_id": "synthetic-receipt"}}
        clock = SimpleNamespace(monotonic=lambda: now, sleep=sleep)
        settings = {
            "GITHUB_ACTIONS": "false" if case == "outside_ci" else "true",
            "OPENRSI_RECEIPT_AUTH_WAIT_SECONDS": str(budget),
        }
        with (
            patch.dict(os.environ, settings, clear=True),
            patch.object(receipts, "time", clock),
            patch.object(receipts, "solver_fetch",
                         side_effect=[HTTPFailure(status) for _ in range(failures)]
                         + ([HTTPFailure(status)] if case == "expired" else []) + ["retained"]) as fetch,
            redirect_stderr(io.StringIO()) as stderr,
        ):
            if case == "eventual":
                try:
                    result = receipts.retrieve_with_binding_wait(OFFLINE_VERIFIER, None, body)
                except HTTPFailure as error:
                    self.fail(f"Receipt binding remained unavailable after {fetch.call_count} read(s): {error}")
                self.assertEqual(result, "retained")
            else:
                with self.assertRaises(HTTPFailure) as failure:
                    receipts.retrieve_with_binding_wait(OFFLINE_VERIFIER, None, body)
                self.assertEqual(failure.exception.status, status)
            waits = case in {"expired", "eventual"}
            self.assertEqual(now - start, budget if waits else 0)
            self.assertEqual(stderr.getvalue().count("no evaluation is started"), int(waits))
            expected = call(OFFLINE_VERIFIER, "/verifications/retrieve", None, document=body)
            self.assertEqual(fetch.call_args_list, [expected] * (failures + 1 if waits else 1))

    @REGRESSION_EXAMPLE_SETTINGS
    @given(version=st.binary(min_size=32, max_size=32).map(bytes.hex),
           use_current=st.booleans(),
           original=st.sampled_from((LEGACY_VALIDITY, VALIDITY, "unknown-policy")),
           requested=st.sampled_from((VALIDITY, LEGACY_VALIDITY)))
    def test_osp_040_retrieval_preserves_original_problem_and_policy(
        self, version, use_current, original, requested,
    ):
        if use_current:
            version = receipts.problem_identity()["version"]
        reference = {
            "evaluation_id": "historical-receipt",
            "source_digest": "a" * 64,
            "problem_set_digest": version,
            "policies_digest": digest({"scoring": SCORING, "validity": original}),
        }
        judge = judge_input(None)
        judge["policies"]["validity"] = requested
        compatible = original == requested or (original, requested) == (LEGACY_VALIDITY, VALIDITY)
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"YUKON_EVALUATION": json.dumps(judge)}, clear=True),
            patch.object(authentication, "authentication", return_value=("synthetic-token", None)),
            patch.object(receipts, "endpoint", return_value=OFFLINE_VERIFIER),
            patch.object(receipts, "retrieve_with_binding_wait", side_effect=lambda base, token, body:
                         synthetic_receipt_response(body, {"scores": [1, 0], "valid": True})) as get,
            redirect_stdout(io.StringIO()),
        ):
            root = Path(temporary)
            write_json(root / "verification.json", reference)
            if compatible:
                result = receipts.check_receipt(root)
                self.assertEqual(get.call_args.args[2]["problem"], {"id": "ecdsa.fail", "version": version})
                self.assertEqual(get.call_args.args[2]["judge"]["policies"]["validity"], original)
                self.assertEqual(result["metrics"]["receiptPolicies"]["validity"], original)
                self.assertEqual(result["metrics"]["benchmarkPolicies"]["validity"], requested)
                self.assertEqual(read_json(root / "verification.json"), reference)
            else:
                with self.assertRaisesRegex(OpenRSIError, "policies are incompatible"):
                    receipts.check_receipt(root)
                get.assert_not_called()

    @REGRESSION_EXAMPLE_SETTINGS
    @given(identity=YUKON_UUIDS, include_baseline=st.booleans(),
           solver=st.sampled_from(("valid", "invalid", "absent")))
    def test_osp_065_registered_solver_receipt_precedes_baseline(self, identity, include_baseline, solver):
        judge = judge_input(None)
        common = {"problem_set_digest": "a" * 64, "source_digest": "b" * 64,
                  "policies_digest": digest(judge["policies"])}
        candidate = {**common, "evaluation_id": identity}
        baseline = {**common, "evaluation_id": "baseline-fixture"}
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {}, clear=True),
            patch.object(authentication, "authentication", return_value=("synthetic-token", None)),
            patch.object(receipts, "endpoint", return_value=OFFLINE_VERIFIER),
            patch.object(receipts, "retrieve_with_binding_wait", side_effect=lambda base, token, body:
                         synthetic_receipt_response(body, {"scores": [1, 0], "valid": True})) as get,
            redirect_stdout(io.StringIO()),
        ):
            root = Path(temporary)
            if include_baseline:
                write_json(root / "verification.json", baseline)
            if solver != "absent":
                write_json(root / "submission/verification.json", candidate if solver == "valid" else [])
            expected_error = ("must be a JSON object" if solver == "invalid" else
                              "Missing verification.json" if solver == "absent" and not include_baseline else None)
            if expected_error:
                with self.assertRaisesRegex(OpenRSIError, expected_error):
                    receipts.check_receipt(root)
                get.assert_not_called()
            else:
                try:
                    receipts.check_receipt(root)
                except OpenRSIError as error:
                    self.fail(f"Expected the retained {solver} receipt to be submitted for retrieval: {error}")
                get.assert_called_once()
                self.assertEqual(get.call_args.args[2]["reference"], candidate if solver == "valid" else baseline)
