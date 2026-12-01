"""Docker workspace runs must not depend on Mac enrollment or expose credentials."""
import json
from pathlib import Path
import signal
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_workspace_bootstrap as fixtures

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/local-dashboard"))
import jobs
import workspace_local


class LocalRunsTest(unittest.TestCase):
    setUp = fixtures.BootstrapTest.setUp
    opener = fixtures.BootstrapTest.opener

    def prepare(self):
        self.bootstrap.prepare()
        for envelope in self.bootstrap.packages:
            from workspace_bootstrap import document
            digest, value = document(envelope)
            folder = self.root / "problems" / digest
            folder.mkdir()
            (folder / "package.tar").write_bytes(self.payloads[value["archive"]["sha256"]])
            jobs.write(folder / "download.json", envelope)
        self.runs = workspace_local.LocalRuns(self.root, self.state, self.mac, self.bootstrap, self.root / "tools")
        return {"request_id": "local-test", "profile": "return-42", "run_mode": "local",
                "problem": "echo.42", "release": "v1", "model": None}

    def test_missing_mac_config_allows_local_run_and_idempotent_retry(self):
        body = self.prepare()
        with patch.object(jobs, "start", return_value=Mock(poll=lambda: None)) as start, \
                patch.object(self.mac, "start", side_effect=AssertionError("No Mac operations")):
            result = self.runs.start(body)
            self.assertEqual(self.runs.start(body)["job"]["run_ids"], result["job"]["run_ids"])
            self.assertEqual(start.call_count, 1)
            self.assertEqual(self.runs.records()[0]["status"], "preparing")
            with self.assertRaisesRegex(ValueError, "different settings"):
                self.runs.start({**body, "max_elapsed_ms": 1000})
        self.assertFalse(self.mac.config_file.exists())
        self.assertFalse(self.runs.records()[0]["attested"])
        self.assertFalse(self.runs.records()[0]["official"])
        run_id, = result["job"]["run_ids"]
        with patch.object(jobs, "read", wraps=jobs.read) as read:
            record, = self.runs.records()
        self.assertEqual(record["comparison"]["batch"], run_id)
        self.assertEqual(record["comparison"]["attempts"], 1)
        self.assertTrue(all(call.args[0].name == "run.json" for call in read.call_args_list))

    def test_selected_credential_is_private_and_attested_endpoint_is_not_reused(self):
        body = self.prepare()
        path = self.mac.profiles_dir / "return-42.json"
        profile = jobs.read(path)
        profile["credentials_file"] = str(self.root / "private-access.json")
        jobs.write(path, profile)
        with patch.object(jobs, "start", return_value=Mock(poll=lambda: None)):
            result = self.runs.start({**body, "model": {"name": "gpt-6-astra", "reasoning_effort": "high"},
                                     "max_cost_microusd": 2000000})
        self.assertNotIn("private-access", json.dumps(self.runs.records()))
        request = jobs.read(self.runs.root / result["job"]["run_ids"][0] / "request.json")
        self.assertEqual(request["settings"]["credentials_file"], profile["credentials_file"])
        with self.assertRaisesRegex(ValueError, "only starts local"):
            self.runs.start({**body, "request_id": "other", "run_mode": "attested"})

    def test_new_requests_create_distinct_repeat_attempts(self):
        body = {**self.prepare(), "repeat": 2, "group": "Trial"}
        with patch.object(jobs, "start", return_value=Mock(poll=lambda: None)):
            first = self.runs.start(body)["job"]["run_ids"]
            retry = self.runs.start(body)["job"]["run_ids"]
            separate = self.runs.start({**body, "request_id": "new-request"})["job"]["run_ids"]
        self.assertEqual(len(set(first)), body["repeat"], "A repeat launch must create distinct attempts")
        self.assertEqual(retry, first, "Retrying the same request must return its original attempts")
        self.assertTrue(set(first).isdisjoint(separate),
                        "A new request must create new attempts for identical settings")
        self.assertCountEqual([run["id"] for run in self.runs.records()], first + separate)

    def test_invalid_publisher_signature_never_reaches_docker(self):
        body = self.prepare()
        with patch.object(jobs, "start", return_value=Mock(poll=lambda: None)):
            result = self.runs.start(body)
        folder = self.runs.root / result["job"]["run_ids"][0]
        with patch.object(workspace_local, "load_tools", side_effect=ValueError("Invalid publisher signature")), \
                patch.object(workspace_local.subprocess, "run") as command:
            workspace_local.execute(folder)
            command.assert_not_called()
        self.assertEqual(jobs.read(folder / "run.json")["status"], "failed")
        self.assertIn("signature", jobs.read(folder / "run.json")["error"])

    def test_comparison_reuses_saved_attempt_and_source_identity(self):
        from workspace_bootstrap import document
        body = self.prepare()
        with patch.object(jobs, "start", return_value=Mock(poll=lambda: None)):
            first, second = self.runs.start({**body, "repeat": 2, "group": "Trial"})["job"]["run_ids"]
            separate, = self.runs.start({**body, "request_id": "separate", "group": "Trial"})["job"]["run_ids"]
        for run_id, digest in ((first, "a" * 64), (second, "b" * 64)):
            folder = self.runs.root / run_id
            (folder / "evidence").mkdir()
            jobs.write(folder / "evidence/report.json", {"harness_sha256": digest, "private": "not public",
                "runtime": {"engine_version": "28.0", "daemon_architecture": "arm64",
                            "execution_mode": "native", "private": "not public"}})
            record = jobs.read(folder / "run.json")
            del record["comparison"]
            jobs.write(folder / "run.json", {**record, "status": "completed"})
        snapshot, _ = document(jobs.read(self.runs.root / first / "request.json")["envelope"])
        records = {record["id"]: record["comparison"] for record in self.runs.records()}
        self.assertEqual(records[first], {"batch": first, "attempts": 2, "source": "a" * 64, "problem": snapshot,
                                          "runtime": ["28.0", "arm64", "native"]})
        self.assertEqual(records[second], {**records[first], "source": "b" * 64})
        self.assertEqual(records[separate], {"batch": separate, "attempts": 1, "problem": snapshot})
        self.assertNotIn("private", json.dumps(records))

    def test_cancelled_before_start_does_not_launch_docker(self):
        body = self.prepare()
        with patch.object(jobs, "start", return_value=Mock(poll=lambda: None)):
            result = self.runs.start(body)
        run_id = result["job"]["run_ids"][0]
        self.runs.cancel(run_id)
        with patch.object(workspace_local, "load_tools") as tools:
            workspace_local.execute(self.runs.root / run_id)
            tools.assert_not_called()
        self.assertEqual(jobs.read(self.runs.root / run_id / "run.json")["status"], "cancelled")

    def test_docker_probe_distinguishes_engine_failure_from_cancellation(self):
        body = self.prepare()
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                with patch.object(jobs, "start", return_value=Mock(poll=lambda: None)):
                    run_id, = self.runs.start({**body, "request_id": f"probe-{cancelled}"})["job"]["run_ids"]
                folder = self.runs.root / run_id
                diagnostic = "Cannot connect to unix:///private/docker.sock"
                probe = (lambda *_: signal.raise_signal(signal.SIGTERM)) if cancelled else ValueError(diagnostic)
                tools = {
                    "problem": Mock(), "problem_delivery": Mock(), "local_execution": Mock(),
                    "check_contract": SimpleNamespace(environment=lambda *_: {
                        "limits": {"harness": {}, "candidate": {}, "scorer": {}}}),
                    "problem_check": SimpleNamespace(docker_runtime=Mock(side_effect=probe)),
                }
                tools["check_contract"].compatibility = Mock()
                with patch.dict(sys.modules, tools), patch.object(workspace_local, "load_tools"):
                    workspace_local.execute(folder)
                record = jobs.read(folder / "run.json")
                self.assertEqual(record["status"], "cancelled" if cancelled else "failed")
                self.assertEqual(record.get("failure_code"), None if cancelled else "docker_unavailable")
                if not cancelled:
                    self.assertEqual(record["error"], diagnostic)
                tools["check_contract"].compatibility.assert_not_called()

    def test_first_stop_during_harness_removal_saves_cleanup_error_without_scoring(self):
        record = self.run_with_harness_removal_failure(lambda: signal.raise_signal(signal.SIGTERM))
        self.assertEqual(record["error"], "Docker cleanup failed; remove these local run resources: fixture-harness")
        self.assertEqual(record["status"], "cancelled")

    def test_harness_removal_type_error_is_reported_directly(self):
        record = self.run_with_harness_removal_failure(Mock(side_effect=TypeError("Invalid Docker arguments")))
        self.assertEqual(record["error"], "Invalid Docker arguments")
        self.assertEqual(record["status"], "failed")

    def run_with_harness_removal_failure(self, removal_failure):
        body = self.prepare()
        with patch.object(jobs, "start", return_value=Mock(poll=lambda: None)):
            run_id, = self.runs.start(body)["job"]["run_ids"]
        folder = self.runs.root / run_id

        def docker(*args):
            if args == ("rm", "-f", "fixture-harness"):
                removal_failure()
            return '{"ExitCode":0}'

        def writable(path):
            path.mkdir(parents=True)
            return path

        author = Mock(docker=Mock(side_effect=docker), write_json=jobs.write)
        author.json_read.return_value = {"execution": {"dockerfile": "Dockerfile", "entrypoint": ["run"]}}
        author.writable.side_effect = writable
        definition = {"id": "echo.42", "release": "v1", "evaluator": {"candidate_path": "answer", "image": "signed"}}
        api = SimpleNamespace(verify=Mock(return_value=definition), extract=Mock())

        class Engine:
            def __init__(self, _, env, __):
                self.env = env

            def run(self):
                pass

            create = Mock(return_value="fixture-harness")
            command = Mock(return_value=(0, ""))
            close = Mock()

        check = Mock(DockerChecks=Engine, docker_runtime=Mock(return_value={}))
        tools = {
            "problem": author, "problem_check": check, "problem_delivery": Mock(), "local_execution": Mock(),
            "check_contract": SimpleNamespace(environment=lambda *_: {
                "limits": {"harness": {}, "candidate": {}, "scorer": {}}}, compatibility=lambda *_: []),
        }
        with patch.dict(sys.modules, tools), patch.object(workspace_local, "load_tools", return_value=api), \
                patch.object(workspace_local, "load_evaluator"), \
                patch.object(workspace_local.draft_local_run, "build_harness", return_value="image"):
            workspace_local.execute(folder)
        author.docker.assert_any_call("rm", "-f", "fixture-harness")
        Engine.close.assert_called_once_with()
        check.score.assert_not_called()
        return jobs.read(folder / "run.json")

    def test_execution_retains_provenance_and_usage_on_failure_or_repeated_stop(self):
        body = self.prepare()
        profile = self.mac.profiles_dir / "return-42.json"
        jobs.write(profile, {**jobs.read(profile), "credentials_file": str(self.root / "fixture-access.json")})
        body.update(model={"name": "gpt-6-astra", "reasoning_effort": "high"}, max_cost_microusd=2000000)
        actual = {"engine_version": "28.0", "daemon_architecture": "arm64", "execution_mode": "native"}
        usage = {"normalized_usd": 0.125, "model_accounting_state": "settled"}
        author = SimpleNamespace(source_files=Mock(return_value={"fixture.txt": b"test"}), digest=Mock(return_value="b"*64),
                                 copy_files=Mock(), write_json=jobs.write)
        api = SimpleNamespace(verify=Mock(return_value={"evaluator": {"image": "signed"}}), extract=Mock())

        class Engine:
            def __init__(self, *_):
                pass

            def close(self):
                pass

        for status in ("completed", "failed", "cancelled"):
            with self.subTest(status=status):
                with patch.object(jobs, "start", return_value=Mock(poll=lambda: None)):
                    run_id, = self.runs.start({**body, "request_id": f"scoring-{status}"})["job"]["run_ids"]
                folder = self.runs.root / run_id
                score = Mock(side_effect=ValueError("Fixture scorer failed")) if status == "failed" else Mock(
                    return_value={"status": "evaluated", "score": 1})
                tools = {
                    "problem": author,
                    "problem_check": SimpleNamespace(DockerChecks=Engine, docker_runtime=Mock(return_value=actual), score=score),
                    "problem_delivery": SimpleNamespace(),
                    "check_contract": SimpleNamespace(environment=lambda *_: {
                        "limits": {"harness": {}, "candidate": {}, "scorer": {}}}, compatibility=lambda *_: []),
                    "local_execution": SimpleNamespace(progress=Mock()),
                }
                runner = Mock(return_value=(folder / "candidate", None, None))
                runner.metadata = {"usage": usage, "harness_exit_code": 0}
                remove_remaining = Mock()
                if status == "cancelled":
                    runner.metadata["usage"] = None

                    def stop_during_cleanup(*_):
                        try:
                            signal.raise_signal(signal.SIGTERM)
                        finally:
                            signal.raise_signal(signal.SIGTERM)
                            remove_remaining()
                            runner.metadata["usage"] = usage

                    runner.side_effect = stop_during_cleanup
                with patch.dict(sys.modules, tools), patch.object(workspace_local, "load_tools", return_value=api), \
                        patch.object(workspace_local, "load_evaluator", return_value="loaded evaluator"), \
                        patch.object(workspace_local.draft_local_run, "LocalHarness", return_value=runner):
                    workspace_local.execute(folder)
                record = jobs.read(folder / "run.json")
                self.assertEqual(record["status"], status)
                if status == "cancelled":
                    remove_remaining.assert_called_once_with()
                    score.assert_not_called()
                else:
                    self.assertEqual(score.call_args.args[2], "loaded evaluator")
                self.assertEqual(record["usage"], usage)
                self.assertEqual(record["comparison"]["batch"], run_id)
                self.assertEqual(record["comparison"]["source"], "b"*64)
                self.assertEqual(record["comparison"]["runtime"], ["28.0", "arm64", "native"])
