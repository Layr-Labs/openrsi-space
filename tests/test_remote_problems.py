"""Solver HTTP lifecycle for scalar packages, with no model calls or Docker."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

from harness_fixture import create_harness
from test_yukon import completed
from openrsi_space.cli import main
from openrsi_space.client.catalog import PublicCatalog
from openrsi_space.client.evaluations import RemoteClient, request_body
from openrsi_space.client.local_check import request_identity
from openrsi_space.client.yukon_publication import prepare
from openrsi_space.challenge.catalog import initial_problems
from openrsi_space.common import OpenRSIError, read_json
from openrsi_space.contracts.package import ADAPTER, JUDGE
from openrsi_space.contracts.results import digest


def problem():
    return {"id": "example", "release": "beta-v2", "adapter": ADAPTER,
            "repository": {"url": "https://example.invalid/problems", "commit": "a" * 40},
            "source_sha256": "b" * 64, "evaluator_image": "sha256:" + "c" * 64,
            "candidate_paths": ["submission"], "judge": deepcopy(JUDGE),
            "metric": {"name": "correctness", "kind": "integer", "direction": "maximize"}}


class RemoteProblemTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.harness, self.state = self.root / "harness", self.root / "state"
        create_harness(self.harness)
        self.problem = problem()
        self.catalog = {"version": 1, "problems": [initial_problems()[0], self.problem],
                        "sources": [{"id": "unprepared", "state": "registered"}]}
        self.jobs, self.posts, self.gets = {}, [], []
        self.score, self.valid, self.status = 1, True, "completed"
        self.fail_post_once = False
        self.catalog_missing = False
        self.transform_result = lambda value: value
        self.transform_outcome = lambda value: value
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def respond(self, code, value):
                data = json.dumps(value).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def authorized(self):
                if self.headers.get("Authorization") != "Bearer synthetic-token":
                    self.respond(401, {"error": "Unauthorized"})
                    return False
                return True

            def do_GET(self):
                fixture.gets.append(self.path)
                if self.path == "/public/problems":
                    fixture.assertIsNone(self.headers.get("Authorization"))
                    if fixture.catalog_missing:
                        return self.respond(404, {"error": "Not found"})
                    return self.respond(200, fixture.catalog)
                if not self.authorized():
                    return
                identity = self.path.split("/")[2]
                request = fixture.jobs[identity]
                result = completed(request, identity)
                result.update(status=fixture.status, valid=fixture.valid)
                if self.path.endswith("/outcomes"):
                    return self.respond(200, fixture.transform_outcome({
                        "protocol": "openrsi-outcomes-v1", "evaluation_id": identity,
                        "receipt_available": False,
                        "evaluation": {"valid": fixture.valid, "reason": "Trusted test verdict.",
                            "score": fixture.score if fixture.valid else None,
                            "metric": request["problem_set"][0]["metric"], "normalized_model_usd": 0}}))
                return self.respond(200, fixture.transform_result(result))

            def do_POST(self):
                if not self.authorized():
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fixture.posts.append((self.path, body))
                if self.path.endswith("/cancel"):
                    identity = self.path.split("/")[2]
                    result = completed(fixture.jobs[identity], identity)
                    result["status"] = "cancelled"
                    return self.respond(200, result)
                fixture.assertEqual(self.path, "/evaluations")
                if body["problem_set"] not in [[p] for p in fixture.catalog["problems"]]:
                    return self.respond(400, {"error": "Stale problem contract"})
                fixture.assertEqual(body["judge"], JUDGE)
                identity = next((key for key, saved in fixture.jobs.items()
                                 if saved["request_id"] == body["request_id"]), str(uuid.uuid4()))
                if identity in fixture.jobs:
                    fixture.assertEqual(fixture.jobs[identity], body)
                fixture.jobs[identity] = body
                if fixture.fail_post_once:
                    fixture.fail_post_once = False
                    return self.respond(503, {"error": "Lost acknowledgement"})
                return self.respond(202, {"evaluation_id": identity, "request_id": body["request_id"]})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def stop():
            server.shutdown()
            server.server_close()
            thread.join()
        self.addCleanup(stop)
        self.base = f"http://127.0.0.1:{server.server_port}"
        env = patch.dict(os.environ, {
            "OPENRSI_EVALUATOR_URL": self.base, "YUKON_API_TOKEN": "synthetic-token",
            "OPENRSI_API_TOKEN": "", "GITHUB_ACTIONS": "",
            "OPENRSI_LOCAL_ECDSA": "", "OPENRSI_LOCAL_TEST": "",
        })
        env.start()
        self.addCleanup(env.stop)
        self.client = RemoteClient(self.state)

    def cli(self, *arguments):
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = main(["--state", str(self.state), *arguments])
        return code, output.getvalue(), error.getvalue()

    def submit(self):
        return self.client.submit(self.harness, problem=self.problem)["evaluation_id"]

    def test_cli_submit_status_wait_raw_score_and_no_receipt(self):
        with patch("openrsi_space.client.local_check.check_submission",
                   side_effect=AssertionError("ECDSA evidence must not gate this package")):
            code, output, error = self.cli("remote", "submit", str(self.harness),
                "--problem", "example", "--problem-release", "beta-v2")
        self.assertEqual(code, 0, error)
        identity = json.loads(output)["evaluation_id"]
        saved = self.client.session(identity)["request"]
        self.assertEqual(saved["problem_set"], [self.problem])
        self.assertEqual(saved["judge"], JUDGE)
        for verb in ("status", "wait", "wait"):
            code, output, error = self.cli("remote", verb, identity)
            self.assertEqual(code, 0, error)
            report = json.loads(output)
            graded = report["evaluation"] if verb == "status" else report
            self.assertEqual(graded["score"], 1)
            self.assertEqual(graded["metric"]["direction"], "maximize")
            self.assertFalse(report["receipt_available"])
            self.assertNotIn("publish-to-yukon", output)
        self.assertEqual(len(self.posts), 1)
        folder = self.client.folder(identity)
        self.assertTrue((folder / "outcome.json").is_file())
        self.assertFalse((folder / "verification.json").exists())
        self.assertFalse((folder / "judgment.json").exists())
        with self.assertRaisesRegex(OpenRSIError, "Yukon receipts"):
            self.client.export_reference(identity)

    def test_zero_is_a_valid_score_for_either_direction_and_invalid_is_unscored(self):
        for direction in ("minimize", "maximize"):
            self.problem["metric"]["direction"] = direction
            self.score = 0
            identity = self.submit()
            self.assertEqual(self.client.wait(identity)["score"], 0)
        self.valid = False
        code, output, _ = self.cli("remote", "submit", str(self.harness),
                                  "--problem", "example", "--wait")
        self.assertNotEqual(code, 0)
        self.assertIsNone(json.loads(output)["score"])
        self.assertFalse(json.loads(output)["valid"])

    def test_lost_acknowledgement_reuses_exact_request_and_cancel_is_bound(self):
        self.fail_post_once = True
        with self.assertRaises(OpenRSIError):
            self.submit()
        identity = self.submit()
        self.assertEqual(len(self.jobs), 1)
        self.assertEqual(self.posts[0][1], self.posts[1][1])
        self.assertEqual(self.client.cancel(identity)["status"], "cancelled")
        self.assertFalse(list((self.state / "remote/pending").glob("*.json")))

    def test_source_inventory_is_not_runnable_and_ambiguous_contracts_require_a_pin(self):
        catalog = PublicCatalog(self.base)
        with self.assertRaisesRegex(OpenRSIError, "No matching runnable"):
            catalog.problem("unprepared")
        other = {**deepcopy(self.problem), "source_sha256": "f" * 64}
        self.catalog["problems"].append(other)
        with self.assertRaisesRegex(OpenRSIError, "Several runnable"):
            catalog.problem("example", release="beta-v2")
        selected = catalog.problem("example", version=digest([other]))
        self.assertEqual(selected, other)
        with self.assertRaisesRegex(OpenRSIError, "No matching runnable"):
            catalog.problem("example", version="0" * 64)

    def test_reject_unsupported_catalog_and_stale_server_contract(self):
        for change in ({"adapter": "future-v2"}, {"judge": {}},
                       {"metric": {"name": "score", "direction": "+"}},
                       {"repository": {"commit": "main"}}):
            self.catalog["problems"] = [{**self.problem, **change}]
            with self.subTest(change=change), self.assertRaises(OpenRSIError):
                PublicCatalog(self.base).problem("example")
        self.catalog["problems"] = [{**self.problem, "source_sha256": "e" * 64}]
        with self.assertRaises(OpenRSIError):
            self.submit()
        self.assertFalse(self.jobs)

    def test_wrong_result_binding_and_malformed_outcomes_fail_closed(self):
        identity = self.submit()
        self.transform_result = lambda r: {**r, "problem_set_digest": "0" * 64}
        with self.assertRaisesRegex(OpenRSIError, "does not match"):
            self.client.wait(identity)
        self.transform_result = lambda r: r
        for changes in ({"score": -1}, {"score": True}, {"score": float("nan")},
                        {"score": 0.5}, {"valid": False}, {"normalized_model_usd": -1},
                        {"metric": {"name": "correctness", "direction": "minimize"}}):
            self.transform_outcome = lambda d: {**d, "evaluation": {**d["evaluation"], **changes}}
            with self.subTest(changes=changes), self.assertRaises(OpenRSIError):
                self.client.wait(identity)
        self.transform_outcome = lambda d: {**d, "evaluation_id": str(uuid.uuid4())}
        with self.assertRaises(OpenRSIError):
            self.client.wait(identity)
        self.assertFalse((self.client.folder(identity) / "outcome.json").exists())

    def test_funding_local_evidence_and_publication_fail_before_credentials_or_submit(self):
        for options in (["--platform-funded"], ["--local-run", "/absent"],
                        ["--publish-to-yukon"]):
            with patch("openrsi_space.cli.commands.model_access_input") as credential:
                code, _, error = self.cli("remote", "submit", str(self.harness),
                                          "--problem", "example", *options)
            self.assertNotEqual(code, 0, error)
            credential.assert_not_called()
        self.assertFalse(self.posts)
        with self.assertRaisesRegex(OpenRSIError, "platform funding"):
            self.client.submit(self.harness, problem=self.problem,
                               evaluation_overrides={"platform_funded": True})
        with self.assertRaisesRegex(OpenRSIError, "Yukon receipts"):
            self.client.submit(self.harness, problem=self.problem, auto_publication={})
        body = request_body(self.harness, self.base, problem=self.problem)
        with self.assertRaisesRegex(OpenRSIError, "Yukon receipts"):
            prepare(self.client, body, {})

    def test_changed_source_after_preparation_cannot_be_submitted(self):
        body = request_body(self.harness, self.base, problem=self.problem)
        check = {"status": "prepared-package", "request_identity": request_identity(body)}
        (self.harness / "changed.txt").write_text("changed after preparation")
        with self.assertRaisesRegex(OpenRSIError, "Submission changed"):
            self.client.submit(self.harness, problem=self.problem, local_check=check)
        self.assertFalse(self.posts)

    def test_failed_run_does_not_fetch_a_score_or_offer_publication(self):
        self.status = "failed"
        identity = self.submit()
        code, _, error = self.cli("remote", "wait", identity)
        self.assertNotEqual(code, 0)
        self.assertIn("failed", error)
        self.assertFalse(any(path.endswith("/outcomes") for path in self.gets))
        self.assertFalse(list((self.state / "remote/pending").glob("*.json")))

    def test_default_and_explicit_ecdsa_requests_are_identical(self):
        plain = request_body(self.harness, self.base)
        selected = PublicCatalog(self.base).problem("ecdsa.fail")
        self.assertEqual(request_body(self.harness, self.base, problem=selected), plain)
        with patch("openrsi_space.cli.commands.model_access_input") as credential:
            code, _, error = self.cli("remote", "submit", str(self.harness), "--problem", "ecdsa.fail")
        self.assertNotEqual(code, 0)
        self.assertIn("Local Dungeness check required", error)
        credential.assert_not_called()
        self.assertFalse(self.posts)

    def test_local_fixture_mode_cannot_replace_an_explicit_server_contract(self):
        with patch.dict(os.environ, {"OPENRSI_LOCAL_TEST": "1", "OPENRSI_LOCAL_PROBLEM_SET": ""}):
            body = request_body(self.harness, self.base, problem=self.problem)
            self.assertEqual(body["evidence_mode"], "local-test")
            self.assertEqual(body["problem_set"], [self.problem])
            with self.assertRaisesRegex(OpenRSIError, "loopback"):
                request_body(self.harness, "https://verifier.example.test", problem=self.problem)
            with patch.dict(os.environ, {"OPENRSI_LOCAL_PROBLEM_SET": "/untrusted/fixture.json"}):
                with self.assertRaisesRegex(OpenRSIError, "fixture overrides"):
                    request_body(self.harness, self.base, problem=self.problem)

    def test_wait_publication_request_is_rejected_before_yukon_access(self):
        identity = self.submit()
        with patch("openrsi_space.client.yukon_publication.yukon.request") as upstream:
            code, _, error = self.cli("remote", "wait", identity, "--publish-to-yukon")
        self.assertNotEqual(code, 0)
        self.assertIn("do not support Yukon receipts", error)
        upstream.assert_not_called()

    def test_journey_reads_package_score_without_fabricating_local_checks_or_receipts(self):
        from openrsi_space.journey import remote_status
        identity = self.submit()
        folder = self.client.folder(identity)
        before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
        report = remote_status(self.state, identity)
        self.assertEqual(report["final_score"], 1)
        self.assertEqual(report["metric"]["direction"], "maximize")
        self.assertNotIn("local", report["completed_phases"])
        self.assertNotIn("readiness", report["completed_phases"])
        self.assertNotIn("optional", report["next_action"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()})

    def test_missing_server_api_and_empty_selectors_do_not_fall_back_to_ecdsa(self):
        for options in (["--problem", ""], ["--problem-version", ""],
                        ["--problem", "example"]):
            self.catalog_missing = options[-1] == "example"
            with patch("openrsi_space.cli.commands.model_access_input") as credential:
                code, _, error = self.cli("remote", "submit", str(self.harness), *options)
            self.assertNotEqual(code, 0)
            credential.assert_not_called()
            if self.catalog_missing:
                self.assertIn("operator must verify package API deployment", error)
        self.assertFalse(self.posts)
