from contextlib import contextmanager, redirect_stderr, redirect_stdout
import functools
import io
import json
import os
from pathlib import Path
import string
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch
from uuid import UUID

from hypothesis import given, strategies as st
import yaml

from openrsi_space.client.transport import HTTPFailure, endpoint
from openrsi_space.common import OpenRSIError, read_json, write_json
from openrsi_space.contracts.accounting import (
    LEGACY_VALIDITY,
    SCORING,
    VALIDITY,
)
from openrsi_space.contracts.results import digest, judge_input
from openrsi_space.integrations.yukon import authentication, receipts, submission
from regression_settings import REGRESSION_EXAMPLE_SETTINGS, install_temporary_hypothesis_storage


setUpModule = install_temporary_hypothesis_storage


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
YUKON_UUIDS = st.uuids().map(str)
OFFLINE_VERIFIER = "https://offline.invalid"


def synthetic_receipt_response(body, judgment):
    return json.dumps({
        **body,
        "artifact": {"kind": "harness-source", "sha256": body["reference"]["source_digest"]},
        "judgment": judgment,
    })


@functools.lru_cache(maxsize=1)
def _benchmark_workflow():
    return yaml.safe_load((REPOSITORY_ROOT / ".github/workflows/benchmark.yml").read_text())


def _retrieve_synthetic_receipt(base, token, body):
    return synthetic_receipt_response(body, {"scores": [1, 0], "valid": True})


@contextmanager
def _receipt_environment(environment, retrieve=_retrieve_synthetic_receipt):
    with (
        patch.dict(os.environ, environment, clear=True),
        patch.object(authentication, "authentication", return_value=("synthetic-token", None)),
        patch.object(receipts, "endpoint", return_value=OFFLINE_VERIFIER),
        patch.object(receipts, "retrieve_with_binding_wait", side_effect=retrieve) as get,
        redirect_stdout(io.StringIO()),
    ):
        yield get


class YukonVerificationTests(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(label=st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=20))
    def test_osp_009_benchmark_workflow_selects_production_verifier(self, label):
        workflow = _benchmark_workflow()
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
            _receipt_environment({"YUKON_EVALUATION": json.dumps(judge)}, retrieve) as get,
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
    @given(board=YUKON_UUIDS, job=YUKON_UUIDS, publication=YUKON_UUIDS, evaluation_id=YUKON_UUIDS,
           explicit=st.booleans(), case=st.sampled_from(("match", "mismatch", "retired")))
    def test_osp_021_submission_binds_only_the_requested_board(
        self, board, job, publication, evaluation_id, explicit, case,
    ):
        other_board = str(UUID(int=UUID(board).int ^ 1))
        selected = "layr-labs/catalyst" if case == "retired" else board
        returned = other_board if case == "mismatch" else board
        reference = {"evaluation_id": evaluation_id}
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
        workflow_env = {
            "GITHUB_ACTIONS": "false" if case == "outside_ci" else "true",
            "OPENRSI_RECEIPT_AUTH_WAIT_SECONDS": str(budget),
        }
        with (
            patch.dict(os.environ, workflow_env, clear=True),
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
            _receipt_environment({"YUKON_EVALUATION": json.dumps(judge)}) as get,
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
            _receipt_environment({}) as get,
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
