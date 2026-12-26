"""Owner-scoped lookup of accepted operations without admitting new work."""

import io
import json
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from openrsi_space.cli import build_parser, remote_command
from openrsi_space.client.evaluations import RemoteClient, request_body
from openrsi_space.client.state import private_json
from openrsi_space.client.transport import HTTPFailure
from openrsi_space.common import OpenRSIError, read_json, write_json
from openrsi_space.contracts.results import PROTOCOL, digest, judge_input


class RecoverOperationTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(tmp)
        self.enterContext(patch("openrsi_space.client.transport.endpoint", return_value="https://example.test"))
        self.enterContext(patch("openrsi_space.client.transport.solver_token", return_value="synthetic"))
        self.client = RemoteClient(self.state)
        self.key = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        self.identity = "bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        self.request = {
            "request_id": self.key,
            "protocol": "retired",
            "problem_set": [{"release": "old"}],
            "source": {"private": "never send me"},
            "pricing": {"expired": True},
        }
        self.proof = {"request_id": self.key, "request_digest": digest(self.request)}
        self.reply = {**self.proof, "evaluation_id": self.identity}
        self.send = self.enterContext(
            patch("openrsi_space.client.transport.solver_fetch", return_value=json.dumps(self.reply).encode())
        )

    def save(self, folder="remote", **updates):
        saved = {**self.request, **updates}
        body = {k: v for k, v in saved.items() if k != "request_id"}
        path = self.state / folder / "pending" / (digest({"base": self.client.base, "body": body}) + ".json")
        write_json(path, saved)
        return path

    def test_recover_without_harness_or_current_catalog(self):
        original = self.save("yukon")
        output = io.StringIO()
        args = build_parser()[0].parse_args(["remote", "recover", self.key])
        with redirect_stdout(output):
            remote_command(args, self.state)
        self.send.assert_called_once_with(
            self.client.base, "/evaluations/resolve", "synthetic", document=self.proof, limit=4096
        )
        self.assertEqual(
            json.loads(output.getvalue()), {"evaluation_id": self.identity, "request_id": self.key}
        )
        self.assertEqual(self.client.session(self.identity)["request"], self.request)
        self.assertEqual((self.client.folder(self.identity) / "session.json").stat().st_mode & 0o777, 0o600)
        self.assertTrue(original.is_file())
        with self.assertRaises(OpenRSIError):
            self.client.export_reference(self.identity)

    def test_no_admission_no_cleanup_on_unavailable_or_inconsistent_lookup(self):
        pending = self.save()
        for reply in (
            HTTPFailure(404),
            HTTPFailure(503),
            b"invalid",
            b"{}",
            *(
                json.dumps({**self.reply, k: v}).encode()
                for k, v in [
                    ("request_id", self.identity),
                    ("request_digest", "c" * 64),
                    ("evaluation_id", "bad"),
                ]
            ),
        ):
            self.send.side_effect = [reply]
            with self.assertRaises(OpenRSIError):
                self.client.recover(self.key)
            self.assertTrue(pending.exists())
            self.assertFalse(self.client.folder(self.identity).exists())
            self.assertEqual(self.send.call_args.args[1], "/evaluations/resolve")

    def test_missing_wrong_endpoint_and_ambiguous_records_do_not_call_service(self):
        self.save()
        with patch.object(self.client, "base", "https://other.example.test"), self.assertRaises(OpenRSIError):
            self.client.recover(self.key)
        self.save("yukon", pricing={})
        for key in (self.identity, self.key, "bad"):
            with self.assertRaises(OpenRSIError):
                self.client.recover(key)
        self.send.assert_not_called()

    def test_existing_session_metadata_is_preserved_and_conflicts_fail(self):
        self.save()
        path = self.client.folder(self.identity) / "session.json"
        for req in (self.request, {**self.request, "request_id": self.identity}):
            write_json(path, {"base": self.client.base, "request": req, "submission": "original"})
            before = path.read_bytes()
            if req == self.request:
                self.client.recover(self.key)
            else:
                with self.assertRaises(OpenRSIError):
                    self.client.recover(self.key)
            self.assertEqual(before, path.read_bytes())

    def test_existing_session_must_belong_to_the_same_endpoint(self):
        pending = self.save()
        path = self.client.folder(self.identity) / "session.json"
        write_json(path, {"base": "https://other.example.test", "request": self.request})
        before = path.read_bytes()
        with self.assertRaisesRegex(OpenRSIError, "endpoint"):
            self.client.recover(self.key)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(pending.exists())

    def test_reference_requires_a_valid_export_path_or_a_private_retained_file(self):
        folder = self.client.folder(self.identity)
        session = {"base": self.client.base, "request": self.request}
        reference = folder / "verification.json"
        write_json(reference, {"evaluation_id": self.identity})
        with patch("openrsi_space.client.evaluations.source_snapshot") as snapshot:
            for invalid in (None, "", 42):
                write_json(folder / "session.json", {**session, "submission": invalid})
                with self.subTest(path=invalid), self.assertRaises(OpenRSIError):
                    self.client.export_reference(self.identity)
            snapshot.assert_not_called()
        write_json(folder / "session.json", {**session, "submission": str(self.state / "moved")})
        self.assertEqual(self.client.export_reference(self.identity), reference)
        write_json(folder / "session.json", session)
        reference.rename(folder / "other.json")
        reference.symlink_to("other.json")
        with self.assertRaises(OpenRSIError):
            self.client.export_reference(self.identity)

    def test_recovered_package_wait_saves_only_the_judgment(self):
        problem = {
            "adapter": "openrsi-problem-v1",
            "id": "fixture",
            "source_sha256": "d" * 64,
            "evaluator_image": "sha256:" + "a" * 64,
            "metric": {"name": "points", "direction": "maximize"},
        }
        self.request.update(
            protocol=PROTOCOL,
            problem_set=[problem],
            source={"digest": "b" * 64},
            evaluation={},
            judge={"policies": {}},
            evidence_mode="remote",
        )
        pending = self.save()
        reply = {**self.reply, "request_digest": digest(self.request)}
        result = {
            "protocol": PROTOCOL,
            "evaluation_id": self.identity,
            "request_id": self.key,
            "status": "completed",
            "valid": True,
            "reason": "fixture",
            "evidence_mode": "remote",
            "source_digest": self.request["source"]["digest"],
            "evaluation_config_digest": digest({}),
            "problem_set_digest": digest([problem]),
            "policies_digest": digest({}),
            "pricing_digest": digest(self.request["pricing"]),
            "observations": [
                {
                    "problem_id": problem["id"],
                    "source_sha256": problem["source_sha256"],
                    "evaluator_image": problem["evaluator_image"],
                    "evaluation": {"score": 7},
                }
            ],
        }
        self.send.side_effect = [json.dumps(value).encode() for value in (reply, result)]
        self.client.recover(self.key)
        output = io.StringIO()
        with redirect_stdout(output):
            remote_command(build_parser()[0].parse_args(["remote", "wait", self.identity]), self.state)
        folder = self.client.folder(self.identity)
        self.assertEqual(json.loads(output.getvalue())["score"], 7)
        self.assertEqual(read_json(folder / "judgment.json")["package"], "fixture")
        self.assertFalse((folder / "verification.json").exists())
        self.assertFalse(pending.exists())
        self.assertEqual(
            [call.args[1] for call in self.send.call_args_list],
            ["/evaluations/resolve", f"/evaluations/{self.identity}"],
        )

    def test_recovered_wait_retains_verification_without_writing_to_a_harness(self):
        from harness_fixture import create_harness
        from test_yukon import completed

        with tempfile.TemporaryDirectory() as folder:
            harness = Path(folder) / "harness"
            create_harness(harness)
            self.request = {**request_body(harness, self.client.base), "request_id": self.key}
            pending = self.save()
        reply = {**self.reply, "request_digest": digest(self.request)}
        result = completed(self.request, self.identity)
        self.send.side_effect = [
            json.dumps(value).encode() for value in (reply, result, result, result, result)
        ]
        self.client.recover(self.key)
        args = build_parser()[0].parse_args(["remote", "wait", self.identity])

        def fail_reference(path, value):
            if path.name == "verification.json":
                raise OSError("disk full")
            private_json(path, value)

        with (
            patch("openrsi_space.client.evaluations.private_json", fail_reference),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            self.client.wait(self.identity)
        self.assertTrue(pending.exists())
        for _ in range(2):
            output = io.StringIO()
            with redirect_stdout(output):
                remote_command(args, self.state)
            reference = Path(json.loads(output.getvalue())["verification"])
            self.assertEqual(reference, self.client.folder(self.identity) / "verification.json")
            self.assertTrue(reference.is_file())
        self.assertFalse(pending.exists())
        path = self.client.folder(self.identity) / "session.json"
        write_json(path, {"base": self.client.base, "request": self.request, "submission": str(harness)})
        original = path.read_bytes()
        output = io.StringIO()
        with redirect_stdout(output):
            remote_command(args, self.state)
        self.assertEqual(Path(json.loads(output.getvalue())["verification"]), reference)
        self.assertEqual(path.read_bytes(), original)
        self.assertNotIn("/evaluations", [call.args[1] for call in self.send.call_args_list])

    def test_uncertain_submit_can_be_resolved_without_a_second_submission(self):
        from harness_fixture import create_harness

        from openrsi_space.credentials import TEMPORARY_GRANT

        for custom in (False, True):
            with self.subTest(custom=custom):
                harness = self.state / str(custom)
                create_harness(harness)
                options = {}
                if custom:
                    config = read_json(harness / "evaluation.json")
                    config["llm_access"]["grant_id"] = TEMPORARY_GRANT
                    write_json(harness / "evaluation.json", config)
                    options = {
                        "model_token": "synthetic-canary",
                        "judge": judge_input(None),
                        "publication": {"harness": True, "traces": False, "license": "MIT"},
                        "execution": read_json(harness / "harness.json")["execution"],
                    }
                    (harness / "harness.json").unlink()
                self.send.reset_mock()
                self.identity = str(uuid.uuid4())
                self.check_uncertain_submit(harness, options)

    def check_uncertain_submit(self, harness, options):
        self.send.side_effect = HTTPFailure(503)
        with patch.dict("os.environ", {"GITHUB_ACTIONS": ""}), self.assertRaises(HTTPFailure):
            self.client.submit(harness, **options)
        original = self.send.call_args.kwargs["document"]
        self.assertEqual(self.send.call_args.args[1], "/evaluations")
        proof = {"request_id": original["request_id"], "request_digest": digest(original)}
        self.send.side_effect = [json.dumps({**proof, "evaluation_id": self.identity}).encode()]
        self.client.recover(original["request_id"])
        self.assertEqual(
            [call.args[1] for call in self.send.call_args_list], ["/evaluations", "/evaluations/resolve"]
        )
        self.assertEqual(self.send.call_args.kwargs["document"], proof)
        self.assertNotIn("model_token", self.send.call_args.kwargs)
        self.assertNotIn("synthetic-canary", json.dumps(self.client.session(self.identity)))

    def test_conflict_and_timeout_keep_pending_and_never_submit(self):
        pending = self.save()
        for failure, message in [
            (HTTPFailure(409), "differs"),
            (TimeoutError(), "inconclusive"),
            (HTTPFailure(401), "401"),
        ]:
            self.send.side_effect = failure
            with self.assertRaisesRegex(OpenRSIError, message):
                self.client.recover(self.key)
            self.assertTrue(pending.exists())
            self.assertEqual(self.send.call_args.args[1], "/evaluations/resolve")

    def test_identical_pending_copies_require_operator_confirmation(self):
        copies = [self.save("yukon"), self.save()]
        with self.assertRaisesRegex(OpenRSIError, "Multiple"):
            self.client.recover(self.key)
        self.send.assert_not_called()
        self.assertTrue(all(path.exists() for path in copies))

    def test_missing_harness_never_returns_a_nonexistent_reference(self):
        self.save()
        self.client.recover(self.key)
        with patch.object(
            RemoteClient, "wait", return_value={"valid": True, "metrics": {"evidenceMode": "remote"}}
        ):
            args = build_parser()[0].parse_args(["remote", "wait", self.identity])
            with self.assertRaisesRegex(OpenRSIError, "verification reference"):
                remote_command(args, self.state)

    def test_unreadable_unrelated_record_does_not_hide_the_saved_request(self):
        pending = self.save()
        other = pending.with_name("f" * 64 + ".json")
        other.write_text("[" * 10000 + "]" * 10000)
        self.assertEqual(self.client.recover(self.key)["evaluation_id"], self.identity)
        self.assertTrue(other.exists())
