from contextlib import redirect_stderr, redirect_stdout
import io
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hypothesis import given, strategies as st

from harness_fixture import create_harness, evaluation
from openrsi_space.challenge.preparation import yaml_file
from openrsi_space.cli import build_parser
from openrsi_space.client.local_check import check_recorded_calls
from openrsi_space.common import read_json, snapshot_directory, write_json
from openrsi_space.contracts.accounting import model_prices
from openrsi_space.integrations.dungeness import local, managed_runtime
from openrsi_space.integrations.dungeness.diagnostics import summarize
from regression_settings import REGRESSION_EXAMPLE_SETTINGS, install_temporary_hypothesis_storage


setUpModule = install_temporary_hypothesis_storage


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
