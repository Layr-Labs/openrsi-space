"""Unit tests for mapping problem runtime declarations and track overrides into Dungeness and client requests."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from harness_fixture import create_harness
from openrsi_space.challenge.catalog import get_problem
from openrsi_space.challenge.preparation import (
    effective_runtime,
    install_task,
    merge_runtime_resources,
    parallel_evaluations,
    resolve_task_runtime,
    runtime_model_concurrency,
    validate_runtime_override,
)
from openrsi_space.cli import build_parser, main as cli_main
from openrsi_space.client.evaluations import RemoteClient, request_body
from openrsi_space.client.local_check import request_identity
from openrsi_space.common import OpenRSIError, snapshot_directory, write_json
from openrsi_space.integrations.dungeness import local as dungeness_local
from openrsi_space.integrations.dungeness.local import (
    load_runtime_file,
    load_track_file,
    problem_files,
)


class RuntimeResourceMappingTests(unittest.TestCase):
    def test_merge_runtime_resources_deep_merges_without_mutating_inputs(self):
        self.assertIsNone(merge_runtime_resources(None, None))
        base = {
            "workspace": {"cpus": 8, "memory_mib": 16384},
            "evaluation": {"max_parallel_evaluations": 2, "max_parallel_model_requests": 4},
            "vm_tier": "large",
        }
        override = {
            "workspace": {"cpus": 16, "storage_mib": 32768},
            "evaluation": {"max_parallel_model_requests": 12},
            "vm_tier": "compute-large",
        }
        base_before = deepcopy(base)
        override_before = deepcopy(override)

        merged = merge_runtime_resources(base, override)
        self.assertEqual(merged, {
            "workspace": {"cpus": 16, "memory_mib": 16384, "storage_mib": 32768},
            "evaluation": {"max_parallel_evaluations": 2, "max_parallel_model_requests": 12},
            "vm_tier": "compute-large",
        })
        merged["workspace"]["cpus"] = 999
        self.assertEqual(base, base_before)
        self.assertEqual(override, override_before)

        self.assertEqual(merge_runtime_resources(base, None), base)
        self.assertEqual(merge_runtime_resources(None, override), override)

    def test_resolve_task_runtime_maps_workspace_and_parallel_evaluations(self):
        execution = {"timeout_sec": 1200}
        document = {
            "runtime": {
                "workspace": {"cpus": 12, "memory_mib": 24576, "storage_mib": 32768},
                "evaluation": {"max_parallel_evaluations": 3, "max_parallel_model_requests": 16},
                "vm_tier": "memory-large",
            }
        }
        resources, policies = resolve_task_runtime(execution, document)
        self.assertEqual(resources["agent"], {
            "timeout_sec": 1200, "cpus": 12, "memory_mb": 24576, "storage_mb": 32768,
        })
        # Dungeness ignores task.policies.evaluation; slots go through the budget policy file.
        self.assertIsNone(policies)
        self.assertEqual(parallel_evaluations(effective_runtime(execution, document)), 3)
        self.assertEqual(runtime_model_concurrency(document), 16)

    def test_runtime_and_override_overwrite_preexisting_execution_resources_and_policies(self):
        execution = {
            "resources": {
                "agent": {"timeout_sec": 3600, "build_timeout_sec": 900, "cpus": 4, "memory_mb": 4096},
                "verifier": {"timeout_sec": 1800, "cpus": 4, "memory_mb": 8192},
            },
            "policies": {
                "network": "policies/network/mediated.yaml",
                "budget": "policies/budget/default.yaml",
            },
        }
        execution_before = deepcopy(execution)

        # Absent runtime leaves execution untouched.
        untouched_resources, untouched_policies = resolve_task_runtime(execution, {})
        self.assertEqual(untouched_resources, execution["resources"])
        self.assertEqual(untouched_policies, execution["policies"])

        # Problem-level runtime overrides pre-existing agent resources and evaluation max_parallel.
        document = {
            "runtime": {
                "workspace": {"cpus": 12, "memory_mib": 24576, "storage_mib": 20480},
                "evaluation": {"max_parallel_evaluations": 4},
            }
        }
        resources, policies = resolve_task_runtime(execution, document)
        self.assertEqual(resources["agent"], {
            "timeout_sec": 3600,
            "build_timeout_sec": 900,
            "cpus": 12,
            "memory_mb": 24576,
            "storage_mb": 20480,
        })
        self.assertEqual(resources["verifier"], execution["resources"]["verifier"])
        self.assertEqual(policies, execution["policies"])
        self.assertEqual(parallel_evaluations(effective_runtime(execution, document)), 4)

        # Track-level runtime_override overrides both execution defaults and document runtime.
        override = {
            "workspace": {"cpus": 24},
            "evaluation": {"max_parallel_evaluations": 2},
        }
        resources_ov, policies_ov = resolve_task_runtime(execution, document, runtime_override=override)
        self.assertEqual(resources_ov["agent"], {
            "timeout_sec": 3600,
            "build_timeout_sec": 900,
            "cpus": 24,
            "memory_mb": 24576,
            "storage_mb": 20480,
        })
        self.assertEqual(resources_ov["verifier"], execution["resources"]["verifier"])
        self.assertEqual(policies_ov, execution["policies"])
        self.assertEqual(parallel_evaluations(effective_runtime(execution, document, runtime_override=override)), 2)

        # Track-level runtime_override also applies directly when document has no runtime (e.g. ECDSA v1).
        ecdsa_resources, ecdsa_policies = resolve_task_runtime(
            execution,
            {},
            runtime_override={
                "workspace": {"cpus": 8, "memory_mib": 16384},
                "evaluation": {"max_parallel_evaluations": 3},
            },
        )
        self.assertEqual(ecdsa_resources["agent"], {
            "timeout_sec": 3600,
            "build_timeout_sec": 900,
            "cpus": 8,
            "memory_mb": 16384,
        })
        self.assertEqual(ecdsa_resources["verifier"], execution["resources"]["verifier"])
        self.assertEqual(ecdsa_policies, execution["policies"])
        self.assertEqual(execution, execution_before)

    def test_runtime_model_concurrency_precedence_and_override(self):
        self.assertEqual(runtime_model_concurrency({}), 4)
        self.assertEqual(runtime_model_concurrency(None), 4)
        self.assertEqual(
            runtime_model_concurrency({"execution": {"runtime": {"evaluation": {"max_parallel_model_requests": 6}}}}),
            6,
        )
        doc = {
            "execution": {"runtime": {"evaluation": {"max_parallel_model_requests": 6}}},
            "runtime": {"evaluation": {"max_parallel_model_requests": 10}},
        }
        self.assertEqual(runtime_model_concurrency(doc), 10)
        self.assertEqual(
            runtime_model_concurrency(doc, runtime_override={"workspace": {"cpus": 8}}),
            10,
        )
        self.assertEqual(
            runtime_model_concurrency(doc, runtime_override={"evaluation": {"max_parallel_model_requests": 16}}),
            16,
        )
        self.assertEqual(
            runtime_model_concurrency(None, runtime_override={"evaluation": {"max_parallel_model_requests": 8}}),
            8,
        )

    BUDGET = {
        "schema_version": 1, "type": "policy", "namespace": "system/dungeness", "id": "no-web",
        "web": {"searches": 0, "fetches": 0},
        "model": {"requests": 1000, "total_tokens": None, "max_usd": 12},
        "evaluation": {"submissions": 200},
    }

    def install_fixture(self, root, runtime_override=None, *, capabilities=("gateway-mediated-evaluator-v1",),
                        budget="policies/budget/no-web.yaml", evaluation=True, install_budget=True):
        """Install one task into a fresh fake runtime and return (runtime, task, assigned)."""
        runtime = root / "dungeness"
        verifier = runtime / "verifiers/demo-verifier"
        verifier.mkdir(parents=True)
        for name in ("Dockerfile", "grade.py", "test.sh", "evaluator.lock.yaml", "serve.py"):
            (verifier / name).write_text("ok\n")
        if capabilities is not None:
            write_json(runtime / "runtime-contract.json", {
                "schema_version": 1, "runtime": "dungeness", "capabilities": list(capabilities),
            })
        if install_budget:
            policy = runtime / (budget or "policies/budget/default.yaml")
            policy.parent.mkdir(parents=True)
            policy.write_text(yaml.safe_dump(self.BUDGET, sort_keys=False))
        execution = {
            "repository": {"url": "https://example.invalid/repo.git", "commit": "a" * 40},
            "candidate_paths": ["src/point_add"],
            "verifier": "demo-verifier",
            "resources": {
                "agent": {"timeout_sec": 3600, "build_timeout_sec": 900, "cpus": 4, "memory_mb": 4096},
                "verifier": {"timeout_sec": 1800, "cpus": 4, "memory_mb": 8192},
            },
            "policies": {"network": "policies/network/mediated.yaml",
                         **({"budget": budget} if budget else {})},
        }
        if evaluation:
            execution["evaluation"] = {"mode": "full-benchmark"}
        problem_path = root / "problem"
        problem_path.mkdir()
        write_json(problem_path / "problem.json", {
            "schema_version": 1, "kind": "problem", "id": "ecdsa.fail", "title": "ecdsa.fail",
            "metric": {"name": "score", "direction": "minimize"}, "execution": execution,
        })
        (problem_path / "instructions.md").write_text("Solve it.\n")
        problem, _ = snapshot_directory(problem_path)
        with patch("openrsi_space.challenge.preparation.require_capabilities"):
            assigned = install_task(runtime, problem_path, problem, "", "run-1",
                                    runtime_override=runtime_override)
        token = assigned["task"].split("/")[-1]
        task_path = runtime / "tasks/projects/catalyst" / token / "task.yaml"
        return runtime, task_path, assigned

    def test_install_task_applies_runtime_override_to_task_yaml(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, task_path, assigned = self.install_fixture(Path(tmp).resolve(), {
                "workspace": {"cpus": 16, "memory_mib": 32768, "storage_mib": 40960},
                "evaluation": {"max_parallel_evaluations": 3},
            })
            task = yaml.safe_load(task_path.read_text())
            self.assertEqual(task["resources"]["agent"], {
                "timeout_sec": 3600,
                "build_timeout_sec": 900,
                "cpus": 16,
                "memory_mb": 32768,
                "storage_mb": 40960,
            })
            self.assertEqual(task["resources"]["verifier"], {"timeout_sec": 1800, "cpus": 4, "memory_mb": 8192})
            self.assertNotIn("evaluation", task["policies"])
            self.assertEqual(task["policies"]["network"], "policies/network/mediated.yaml")
            self.assertEqual(task["policies"]["budget"],
                             task_path.parent.relative_to(runtime).as_posix() + "/budget-policy.yaml")

    def test_one_or_undeclared_evaluation_slot_leaves_task_unchanged(self):
        installed = {}
        for label, override in (("none", None),
                                ("one", {"evaluation": {"max_parallel_evaluations": 1}}),
                                ("legacy-runtime", {"evaluation": {"max_parallel_evaluations": 1}})):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                runtime, task_path, _ = self.install_fixture(
                    Path(tmp).resolve(), override,
                    capabilities=None if label == "legacy-runtime" else ("gateway-mediated-evaluator-v1",))
                installed[label] = task_path.read_bytes()
                self.assertFalse((task_path.parent / "budget-policy.yaml").exists())
                task = yaml.safe_load(installed[label])
                self.assertEqual(task["policies"], {"network": "policies/network/mediated.yaml",
                                                    "budget": "policies/budget/no-web.yaml"})
        self.assertEqual(installed["one"], installed["none"])
        self.assertEqual(installed["legacy-runtime"], installed["none"])

    def test_parallel_evaluations_write_a_per_run_budget_policy(self):
        for budget in ("policies/budget/no-web.yaml", None):
            with self.subTest(budget=budget), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                runtime, task_path, assigned = self.install_fixture(
                    root, {"evaluation": {"max_parallel_evaluations": 3}}, budget=budget)
                original = runtime / (budget or "policies/budget/default.yaml")
                before = original.read_bytes()
                task = yaml.safe_load(task_path.read_text())
                per_run = task_path.parent / "budget-policy.yaml"
                self.assertEqual(task["policies"]["budget"], per_run.relative_to(runtime).as_posix())
                self.assertEqual(task["policies"]["network"], "policies/network/mediated.yaml")
                self.assertNotIn("evaluation", task["policies"])
                # Everything except the slot count is the problem's own policy.
                self.assertEqual(yaml.safe_load(per_run.read_text()),
                                 {**self.BUDGET, "evaluation": {"submissions": 200, "max_parallel": 3}})
                self.assertEqual(original.read_bytes(), before)
                self.assertEqual(yaml.safe_load(before), self.BUDGET)
                # The task directory is committed with the run, so the copy travels with it.
                self.assertIn(task_path.parent.relative_to(runtime).as_posix(), assigned["added_paths"])

    def test_parallel_evaluations_fail_closed_without_support(self):
        override = {"evaluation": {"max_parallel_evaluations": 2}}
        for label, options, message in (
            ("legacy runtime", {"capabilities": None}, "gateway-mediated-evaluator-v1"),
            ("undeclared capability", {"capabilities": ("assigned-problem-service-v1",)},
             "gateway-mediated-evaluator-v1"),
            ("missing budget policy", {"install_budget": False}, "requires the budget policy"),
            ("no development evaluator", {"evaluation": False}, "no development evaluator"),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaisesRegex(OpenRSIError, message):
                    self.install_fixture(Path(tmp).resolve(), override, **options)

    def test_partial_override_changes_only_declared_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, baseline_path, _ = self.install_fixture(Path(tmp).resolve() / "baseline")
            baseline = yaml.safe_load(baseline_path.read_text())
        self.assertEqual(baseline["resources"]["agent"],
                         {"timeout_sec": 3600, "build_timeout_sec": 900, "cpus": 4, "memory_mb": 4096})
        for override in ({"evaluation": {"max_parallel_model_requests": 2}}, {"vm_tier": "large"}):
            with self.subTest(override=override), tempfile.TemporaryDirectory() as tmp:
                _, task_path, _ = self.install_fixture(Path(tmp).resolve(), override)
                task = yaml.safe_load(task_path.read_text())
                self.assertEqual(task["resources"], baseline["resources"])
                self.assertEqual(task["policies"], baseline["policies"])

    def test_problem_files_includes_merged_runtime_when_present(self):
        selected = get_problem("ecdsa.fail")
        base_doc = json.loads(problem_files(selected)["problem.json"].decode())
        self.assertNotIn("runtime", base_doc)

        overridden = json.loads(problem_files(
            selected,
            runtime_override={
                "workspace": {"cpus": 8, "memory_mib": 16384},
                "evaluation": {"max_parallel_evaluations": 2, "max_parallel_model_requests": 8},
                "vm_tier": "large",
            },
        )["problem.json"].decode())
        self.assertEqual(overridden["runtime"], {
            "workspace": {"cpus": 8, "memory_mib": 16384},
            "evaluation": {"max_parallel_evaluations": 2, "max_parallel_model_requests": 8},
            "vm_tier": "large",
        })

        selected_with_runtime = {
            **deepcopy(selected),
            "runtime": {
                "workspace": {"cpus": 4, "memory_mib": 8192},
                "evaluation": {"max_parallel_evaluations": 1, "max_parallel_model_requests": 4},
                "vm_tier": "standard",
            },
        }
        before = deepcopy(selected_with_runtime)
        merged_doc = json.loads(problem_files(
            selected_with_runtime,
            runtime_override={"workspace": {"cpus": 12}, "vm_tier": "compute-large"},
        )["problem.json"].decode())
        self.assertEqual(merged_doc["runtime"], {
            "workspace": {"cpus": 12, "memory_mib": 8192},
            "evaluation": {"max_parallel_evaluations": 1, "max_parallel_model_requests": 4},
            "vm_tier": "compute-large",
        })
        self.assertEqual(selected_with_runtime, before)

    def test_request_body_and_submit_track_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            harness = root / "harness"
            state = root / "state"
            create_harness(harness)
            base = "https://verifier.example.test"

            omitted = request_body(harness, base)
            self.assertNotIn("track_id", omitted)

            for valid in ("a", "ecdsa-sprint", "track-01", "a" + "b" * 63):
                with self.subTest(valid=valid):
                    body = request_body(harness, base, track_id=valid)
                    self.assertEqual(body["track_id"], valid)
                    self.assertNotEqual(request_identity(body), request_identity(omitted))

            for invalid in ("", "-leading", "Uppercase", "bad_underscore", "has space", "a" * 65, "valid\n", 123):
                with self.subTest(invalid=invalid), self.assertRaises(OpenRSIError):
                    request_body(harness, base, track_id=invalid)

            captured = {}

            def fake_fetch(url, route, bearer, *, document=None, **kwargs):
                captured["route"] = route
                captured["document"] = document
                return json.dumps({
                    "evaluation_id": "11111111-1111-4111-8111-111111111111",
                    "request_id": document["request_id"],
                })

            with (patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
                  patch("openrsi_space.client.evaluations.transport.endpoint", return_value=base),
                  patch("openrsi_space.client.evaluations.transport.solver_token", return_value="tok"),
                  patch("openrsi_space.client.evaluations.transport.solver_fetch", side_effect=fake_fetch)):
                client = RemoteClient(state)
                client.submit(harness, track_id="ecdsa-sprint")
                self.assertEqual(captured["route"], "/evaluations")
                self.assertEqual(captured["document"]["track_id"], "ecdsa-sprint")

                with self.assertRaises(OpenRSIError):
                    client.submit(harness, track_id="INVALID_TRACK")

    def test_local_prepare_forwards_runtime_override(self):
        override = {
            "workspace": {"cpus": 12, "memory_mib": 24576},
            "evaluation": {"max_parallel_evaluations": 3, "max_parallel_model_requests": 10},
            "vm_tier": "compute-large",
        }
        seen = {}
        real_problem_files = dungeness_local.problem_files
        real_concurrency = runtime_model_concurrency

        def spy_problem_files(selected, *, runtime_override=None):
            seen["problem_files"] = runtime_override
            return real_problem_files(selected, runtime_override=runtime_override)

        def spy_install_task(runtime, problem_path, problem, strategy, run_id, *, runtime_override=None):
            seen["install_task"] = runtime_override
            seen["problem_doc_runtime"] = problem["document"].get("runtime")
            return {
                "task": "task:projects/catalyst/demo",
                "checkpoint": "checkpoint:projects/catalyst/demo/" + "a" * 40,
                "initialization": {"mode": "scaffold"},
                "candidate_paths": ["src/point_add"],
                "problem_service": {"url": "http://gateway:8080/task", "sha256": "b" * 64},
                "added_paths": [],
            }

        def spy_concurrency(document, *, default=4, runtime_override=None):
            seen["concurrency"] = runtime_override
            return real_concurrency(document, default=default, runtime_override=runtime_override)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            harness = root / "harness"
            state = root / "state"
            source = root / "dungeness-src"
            source.mkdir()
            (source / "dungeness").write_text("#!/bin/sh\n")
            create_harness(harness)
            evaluation = json.loads((harness / "evaluation.json").read_text())

            def fake_git(cwd, *args):
                if args == ("status", "--porcelain"):
                    return ""
                if args == ("rev-parse", "HEAD"):
                    return "c" * 40
                if args and args[0] == "clone":
                    Path(args[-1]).mkdir(parents=True, exist_ok=True)
                    return ""
                return ""

            with (patch.object(dungeness_local, "git", side_effect=fake_git),
                  patch.object(dungeness_local, "require_problem_service_runtime"),
                  patch.object(dungeness_local, "model_profile", return_value={"provider": "openai", "request_model": "gpt-5.6-sol"}),
                  patch.object(dungeness_local.executable, "build", return_value={"id": "build-1", "source_digest": snapshot_directory(harness, exclude=dungeness_local.executable.SOURCE_EXCLUDES)[0]["version"]}),
                  patch.object(dungeness_local, "install_agent", return_value=("agent:demo", [])),
                  patch.object(dungeness_local, "problem_files", side_effect=spy_problem_files),
                  patch.object(dungeness_local, "install_task", side_effect=spy_install_task),
                  patch.object(dungeness_local, "runtime_model_concurrency", side_effect=spy_concurrency)):
                metadata = dungeness_local.prepare(
                    state, harness, source, evaluation, runtime_override=override,
                )
            spec = yaml.safe_load(Path(metadata["spec_path"]).read_text())
            self.assertEqual(seen["problem_files"], override)
            self.assertEqual(seen["install_task"], override)
            self.assertEqual(seen["problem_doc_runtime"], override)
            self.assertEqual(seen["concurrency"], override)
            self.assertEqual(spec["model_access"]["max_parallel_requests"], 10)

    def test_invalid_runtime_values_fail_closed(self):
        for bad in (
            {"runtime": {"workspace": {"cpus": 0}}},
            {"runtime": {"workspace": {"memory_mib": True}}},
            {"runtime": {"workspace": "not-an-object"}},
            {"runtime": {"evaluation": {"max_parallel_evaluations": 99}}},
            {"runtime": {"evaluation": "not-an-object"}},
        ):
            with self.subTest(bad=bad), self.assertRaises(OpenRSIError):
                resolve_task_runtime({}, bad)
        with self.assertRaises(OpenRSIError):
            resolve_task_runtime({}, {}, runtime_override="not-an-object")
        with self.assertRaises(OpenRSIError):
            runtime_model_concurrency({"runtime": {"evaluation": {"max_parallel_model_requests": 0}}})
        with self.assertRaises(OpenRSIError):
            runtime_model_concurrency({}, runtime_override={"evaluation": {"max_parallel_model_requests": 65}})

    def test_cli_parser_exposes_track_and_runtime_flags(self):
        parser, _ = build_parser()

        remote_with_track = parser.parse_args(["remote", "submit", "harness", "--track", "ecdsa-sprint"])
        self.assertEqual(remote_with_track.track, "ecdsa-sprint")

        remote_without_track = parser.parse_args(["remote", "submit", "harness"])
        self.assertIsNone(remote_without_track.track)

        local_with_track = parser.parse_args(["local", "run", "harness", "--track-file", "track.json"])
        self.assertEqual(local_with_track.track_file, Path("track.json"))
        self.assertIsNone(local_with_track.runtime_file)

        local_with_runtime = parser.parse_args(["local", "run", "harness", "--runtime-file", "runtime.json"])
        self.assertEqual(local_with_runtime.runtime_file, Path("runtime.json"))
        self.assertIsNone(local_with_runtime.track_file)

        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            parser.parse_args(["local", "run", "harness", "--track-file", "a.json", "--runtime-file", "b.json"])
        self.assertEqual(ctx.exception.code, 2)

    def test_cli_remote_submit_wires_track_id_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            harness = root / "harness"
            state = root / "state"
            create_harness(harness)
            base = "https://verifier.example.test"
            captured = []

            def fake_fetch(url, route, bearer, *, document=None, **kwargs):
                captured.append((route, document))
                return json.dumps({
                    "evaluation_id": "22222222-2222-4222-8222-222222222222",
                    "request_id": document["request_id"],
                })

            def fake_check_submission(st, pkg, body, endpoint, *, local_run=None):
                return {"status": "passed", "request_identity": request_identity(body)}

            with (patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
                  patch("openrsi_space.client.transport.endpoint", return_value=base),
                  patch("openrsi_space.client.transport.solver_token", return_value="tok"),
                  patch("openrsi_space.client.transport.solver_fetch", side_effect=fake_fetch),
                  patch("openrsi_space.client.local_check.check_submission", side_effect=fake_check_submission)):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = cli_main([
                        "--state", str(state), "remote", "submit", str(harness), "--track", "ecdsa-sprint",
                    ])
                self.assertEqual(code, 0, err.getvalue())
                self.assertEqual(len(captured), 1)
                self.assertEqual(captured[0][0], "/evaluations")
                self.assertEqual(captured[0][1]["track_id"], "ecdsa-sprint")

                # Omitting --track preserves backward-compatible request without track_id.
                captured.clear()
                out2, err2 = io.StringIO(), io.StringIO()
                with redirect_stdout(out2), redirect_stderr(err2):
                    code2 = cli_main(["--state", str(state), "remote", "submit", str(harness)])
                self.assertEqual(code2, 0, err2.getvalue())
                self.assertEqual(len(captured), 1)
                self.assertNotIn("track_id", captured[0][1])

                # Invalid --track fails closed before any network call.
                captured.clear()
                out3, err3 = io.StringIO(), io.StringIO()
                with redirect_stdout(out3), redirect_stderr(err3):
                    code3 = cli_main([
                        "--state", str(state), "remote", "submit", str(harness), "--track", "INVALID_TRACK",
                    ])
                self.assertEqual(code3, 1)
                self.assertIn("Invalid track_id", err3.getvalue())
                self.assertEqual(captured, [])

    def _run_local_prepare_cli(self, extra_args, *, expect_code=0):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            harness = root / "harness"
            state = root / "state"
            source = root / "dungeness-src"
            (source / "verifiers/ecdsa-fail/benchmark-sh").mkdir(parents=True)
            (source / "scaffolds/ecdsa-point-add-sdk-v1").mkdir(parents=True)
            (source / "dungeness").write_text("#!/bin/sh\n")
            for name in ("Dockerfile", "grade.py", "test.sh", "evaluator.lock.yaml", "serve.py"):
                (source / "verifiers/ecdsa-fail/benchmark-sh" / name).write_text("ok\n")
            (source / "policies/budget").mkdir(parents=True)
            (source / "policies/budget/default.yaml").write_text(yaml.safe_dump(self.BUDGET, sort_keys=False))
            (source / "scaffolds/ecdsa-point-add-sdk-v1/scaffold.yaml").write_text(
                yaml.safe_dump({
                    "schema_version": 2,
                    "type": "scaffold",
                    "candidate_path": "src/point_add",
                })
            )
            create_harness(harness)
            source_digest = snapshot_directory(
                harness, exclude=dungeness_local.executable.SOURCE_EXCLUDES
            )[0]["version"]

            def fake_git(cwd, *args):
                if args == ("status", "--porcelain"):
                    return ""
                if args == ("rev-parse", "HEAD"):
                    return "c" * 40
                if args and args[0] == "clone":
                    import shutil
                    shutil.copytree(source, Path(args[-1]))
                    return ""
                return ""

            # Build real files in root when caller passes callables, else literal args.
            resolved_args = [arg(root) if callable(arg) else arg for arg in extra_args]
            out, err = io.StringIO(), io.StringIO()
            with (patch.object(dungeness_local, "git", side_effect=fake_git),
                  patch.object(dungeness_local, "require_problem_service_runtime"),
                  patch("openrsi_space.challenge.preparation.require_capabilities"),
                  patch("openrsi_space.challenge.preparation.missing_capabilities", return_value=[]),
                  patch.object(dungeness_local, "model_profile",
                               return_value={"provider": "openai", "request_model": "gpt-5.6-sol"}),
                  patch.object(dungeness_local.executable, "build",
                               return_value={"id": "build-1", "source_digest": source_digest}),
                  patch.object(dungeness_local, "install_agent", return_value=("agent:demo", [])),
                  redirect_stdout(out), redirect_stderr(err)):
                code = cli_main([
                    "--state", str(state), "local", "run", str(harness),
                    "--dungeness", str(source), "--local-only", "--prepare-only",
                    *resolved_args,
                ])
            self.assertEqual(code, expect_code, f"stderr={err.getvalue()}")
            if code != 0:
                return None, None, None, None, err.getvalue()
            metadata = json.loads(out.getvalue())
            artifacts = Path(metadata["artifacts"])
            problem_doc = json.loads((artifacts / "inputs/problem/problem.json").read_text())
            spec = yaml.safe_load(Path(metadata["spec_path"]).read_text())
            token = spec["task"].split("/")[-1]
            task = yaml.safe_load(
                (Path(metadata["runtime"]) / "tasks/projects/catalyst" / token / "task.yaml").read_text()
            )
            # The runtime is removed with the temporary directory; keep the policy it compiles against.
            self.last_budget_policy = (task["policies"]["budget"], yaml.safe_load(
                (Path(metadata["runtime"]) / task["policies"]["budget"]).read_text()))
            return metadata, problem_doc, task, spec, err.getvalue()

    def test_cli_local_run_track_file_and_runtime_file_end_to_end(self):
        track_runtime = {
            "workspace": {"cpus": 16, "memory_mib": 32768, "storage_mib": 40960},
            "evaluation": {"max_parallel_evaluations": 3, "max_parallel_model_requests": 12},
            "vm_tier": "compute-large",
        }

        def make_track(root):
            path = root / "track.json"
            write_json(path, {
                "schema_version": 1,
                "kind": "research-track",
                "id": "ecdsa-fast",
                "title": "ECDSA Fast",
                "problem": {"id": "ecdsa.fail", "release": "v1"},
                "run_limits": {"max_seconds": 600, "max_model_credits": 10},
                "runtime": track_runtime,
            })
            return str(path)

        metadata, problem_doc, task, spec, stderr = self._run_local_prepare_cli(["--track-file", make_track])
        self.assertEqual(metadata["runtime_override"], track_runtime)
        self.assertEqual(problem_doc["runtime"], track_runtime)
        self.assertEqual(task["resources"]["agent"], {
            "timeout_sec": 3600,
            "build_timeout_sec": 900,
            "cpus": 16,
            "memory_mb": 32768,
            "storage_mb": 40960,
        })
        self.assertEqual(task["resources"]["verifier"]["memory_mb"], 8192)
        self.assertEqual(task["policies"]["network"], "policies/network/mediated.yaml")
        self.assertNotIn("evaluation", task["policies"])
        budget_path, budget = self.last_budget_policy
        self.assertEqual(budget_path, task["policies"]["budget"])
        self.assertTrue(budget_path.endswith("/budget-policy.yaml"))
        self.assertEqual(budget["evaluation"], {"submissions": 200, "max_parallel": 3})
        self.assertEqual(spec["model_access"]["max_parallel_requests"], 12)
        self.assertIn("ecdsa-fast", stderr)
        self.assertIn("exceeds track limit", stderr)

        # Track without runtime block (e.g. ecdsa-sprint) leaves ECDSA defaults untouched.
        def make_plain_track(root):
            path = root / "plain-track.json"
            write_json(path, {
                "schema_version": 1,
                "kind": "research-track",
                "id": "ecdsa-sprint",
                "problem": {"id": "ecdsa.fail", "release": "v1"},
                "run_limits": {"max_seconds": 1200, "max_model_credits": 20},
            })
            return str(path)

        metadata2, problem_doc2, task2, spec2, _ = self._run_local_prepare_cli(["--track-file", make_plain_track])
        self.assertNotIn("runtime_override", metadata2)
        self.assertNotIn("runtime", problem_doc2)
        self.assertEqual(task2["resources"]["agent"]["cpus"], 4)
        self.assertEqual(task2["resources"]["agent"]["memory_mb"], 4096)
        self.assertEqual(spec2["model_access"]["max_parallel_requests"], 4)

        # --runtime-file accepts both bare runtime dict and {"runtime": ...} wrapper.
        for label, payload in (
            ("bare", {"workspace": {"cpus": 8, "memory_mib": 16384}, "evaluation": {"max_parallel_model_requests": 8}}),
            ("wrapped", {"runtime": {"workspace": {"cpus": 8, "memory_mib": 16384}, "evaluation": {"max_parallel_model_requests": 8}}}),
        ):
            with self.subTest(label=label):
                def make_runtime(root, data=payload):
                    path = root / f"runtime-{label}.json"
                    write_json(path, data)
                    return str(path)

                _, problem_doc3, task3, spec3, _ = self._run_local_prepare_cli(["--runtime-file", make_runtime])
                self.assertEqual(problem_doc3["runtime"]["workspace"], {"cpus": 8, "memory_mib": 16384})
                self.assertEqual(task3["resources"]["agent"]["cpus"], 8)
                self.assertEqual(task3["resources"]["agent"]["memory_mb"], 16384)
                self.assertEqual(spec3["model_access"]["max_parallel_requests"], 8)

    def test_cli_local_run_track_and_runtime_files_fail_closed(self):
        selected = get_problem("ecdsa.fail")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with self.assertRaises(OpenRSIError):
                load_track_file(root / "missing.json", selected)
            with self.assertRaises(OpenRSIError):
                load_runtime_file(root / "missing.json")

            bad_json = root / "bad.json"
            bad_json.write_text("{not valid json")
            with self.assertRaises(OpenRSIError):
                load_track_file(bad_json, selected)
            with self.assertRaises(OpenRSIError):
                load_runtime_file(bad_json)

            for name, payload in (
                ("wrong-problem", {"schema_version": 1, "kind": "research-track", "problem": {"id": "other.prob", "release": "v1"}}),
                ("wrong-release", {"schema_version": 1, "kind": "research-track", "problem": {"id": "ecdsa.fail", "release": "v2"}}),
                ("wrong-kind", {"schema_version": 1, "kind": "problem", "problem": {"id": "ecdsa.fail", "release": "v1"}}),
                ("wrong-version", {"schema_version": 2, "kind": "research-track"}),
                ("bad-limits", {"schema_version": 1, "kind": "research-track", "run_limits": {"max_seconds": 0}}),
                ("bad-credits", {"schema_version": 1, "kind": "research-track", "run_limits": {"max_model_credits": -5}}),
                ("bad-runtime-tier", {"schema_version": 1, "kind": "research-track", "runtime": {"vm_tier": "nonexistent"}}),
                ("bad-runtime-key", {"schema_version": 1, "kind": "research-track", "runtime": {"unknown": 1}}),
                ("bad-runtime-cpus", {"schema_version": 1, "kind": "research-track", "runtime": {"workspace": {"cpus": 0}}}),
            ):
                with self.subTest(track=name):
                    path = root / f"{name}.json"
                    write_json(path, payload)
                    with self.assertRaises(OpenRSIError):
                        load_track_file(path, selected)

            for name, payload in (
                ("empty", {}),
                ("null-wrapped", {"runtime": None}),
                ("unknown-key", {"bogus": True}),
                ("bad-tier", {"vm_tier": "unknown-tier"}),
                ("bad-eval", {"evaluation": {"max_parallel_evaluations": 99}}),
            ):
                with self.subTest(runtime=name):
                    path = root / f"rt-{name}.json"
                    write_json(path, payload)
                    with self.assertRaises(OpenRSIError):
                        load_runtime_file(path)

        # CLI fails closed with exit code 1 on mismatched track problem.
        def make_mismatched_track(root):
            path = root / "mismatch.json"
            write_json(path, {
                "schema_version": 1,
                "kind": "research-track",
                "id": "other-track",
                "problem": {"id": "consensus.fast", "release": "v1"},
                "runtime": {"workspace": {"cpus": 8}},
            })
            return str(path)

        _, _, _, _, stderr = self._run_local_prepare_cli(["--track-file", make_mismatched_track], expect_code=1)
        self.assertIn("does not match selected problem", stderr)
        self.assertIsNone(validate_runtime_override(None))


if __name__ == "__main__":
    unittest.main()
