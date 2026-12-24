"""Unit tests for --track, model_preflight, load_track_document, and max_dev_evaluations wiring."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openrsi_space.cli import main
from openrsi_space.cli.parser import build_parser
from openrsi_space.client import model_preflight
from openrsi_space.common import OpenRSIError, read_json, write_json
from openrsi_space.contracts.results import digest
from openrsi_space.integrations.dungeness import local as legacy_local
from openrsi_space.integrations.dungeness import local_package

from test_local_package import (
    _make_dungeness_checkout,
    _make_harness_dir,
    _make_problem_dir,
    _make_tools_checkout,
)


def _hosted_catalog(
    *,
    problem_id: str = "demo-pkg",
    release: str = "v1",
    source_sha256: str = "a" * 64,
    tools_sha256: str = "b" * 64,
    track_id: str = "demo-sprint",
    max_seconds: int = 3600,
    max_model_credits: int | float = 20,
    max_dev_evaluations: object = ...,
    extra_tracks: list[dict] | None = None,
) -> dict:
    problem = {
        "id": problem_id,
        "release": release,
        "adapter": "openrsi-problem-v1",
        "source_sha256": source_sha256,
        "evaluator_image": "sha256:" + "e" * 64,
        "metric": {"name": "score", "direction": "maximize"},
        "judge": {"kind": "package"},
    }
    contract_sha = digest([problem])
    run_limits: dict = {"max_seconds": max_seconds, "max_model_credits": max_model_credits}
    if max_dev_evaluations is not ...:
        run_limits["max_dev_evaluations"] = max_dev_evaluations
    track = {
        "id": track_id,
        "problem": {"id": problem_id, "release": release, "contract_sha256": contract_sha},
        "run_limits": run_limits,
    }
    tracks = [track, *(extra_tracks or [])]
    return {
        "problems": [problem],
        "funded_packages": {contract_sha: {"tools_sha256": tools_sha256}},
        "tracks": tracks,
    }


class LocalPackageTrackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.tools = _make_tools_checkout(self.root / "tools")
        self.dungeness = _make_dungeness_checkout(self.root / "dungeness")
        self.problem = _make_problem_dir(self.root / "problem")
        self.offline_harness = _make_harness_dir(self.root / "offline-harness", with_eval_json=False)
        self.live_harness = _make_harness_dir(self.root / "live-harness", with_eval_json=True)
        self.state = self.root / "state"
        _, self.env, self.src_hash, self.tls_hash, _ = local_package.load_problem_metadata(
            self.problem, self.tools
        )

    def test_parser_accepts_track_flag_and_requires_problem_dir(self):
        parser, _ = build_parser()
        default_args = parser.parse_args(["local", "run", str(self.live_harness)])
        self.assertIsNone(default_args.track)

        parsed = parser.parse_args([
            "local", "run", str(self.live_harness),
            "--problem-dir", str(self.problem),
            "--track", "ecdsa-sprint",
        ])
        self.assertEqual(parsed.track, "ecdsa-sprint")

        err = io.StringIO()
        with redirect_stderr(err):
            code = main([
                "--state", str(self.state), "local", "run", str(self.live_harness),
                "--track", "ecdsa-sprint",
            ])
        self.assertEqual(code, 1)
        self.assertIn("--track requires --problem-dir", err.getvalue())

        # Invalid track_id format fails closed before touching preflight or files.
        for bad_track in ("UPPER", "-leading", "bad_track", ""):
            with self.subTest(bad_track=bad_track):
                err = io.StringIO()
                with redirect_stderr(err):
                    code = main([
                        "--state", str(self.state), "local", "run", str(self.live_harness),
                        "--problem-dir", str(self.problem),
                        "--openrsi-problems", str(self.tools),
                        f"--track={bad_track}",
                    ])
                self.assertEqual(code, 1)
                self.assertIn("Invalid track_id", err.getvalue())

    def test_model_preflight_track_entry_and_track_max_dev_evaluations(self):
        track = {"id": "ecdsa-sprint", "run_limits": {"max_dev_evaluations": 40}}
        catalog = {"tracks": [track, {"id": "other-track"}]}
        self.assertEqual(model_preflight.track_entry(catalog, "ecdsa-sprint"), track)

        for bad_catalog, bad_id in (
            (catalog, "missing-track"),
            ({"tracks": [track, dict(track)]}, "ecdsa-sprint"),
            ({"tracks": None}, "ecdsa-sprint"),
            ({"tracks": "invalid"}, "ecdsa-sprint"),
            (catalog, "INVALID_ID"),
        ):
            with self.subTest(bad_id=bad_id, tracks=bad_catalog.get("tracks")), self.assertRaises(OpenRSIError):
                model_preflight.track_entry(bad_catalog, bad_id)

        self.assertIsNone(model_preflight.track_max_dev_evaluations(None))
        self.assertIsNone(model_preflight.track_max_dev_evaluations({}))
        self.assertIsNone(model_preflight.track_max_dev_evaluations({"run_limits": {}}))
        self.assertIsNone(model_preflight.track_max_dev_evaluations({"run_limits": {"max_dev_evaluations": None}}))
        self.assertEqual(model_preflight.track_max_dev_evaluations({"run_limits": {"max_dev_evaluations": 0}}), 0)
        self.assertEqual(model_preflight.track_max_dev_evaluations({"run_limits": {"max_dev_evaluations": 40}}), 40)
        self.assertEqual(model_preflight.track_max_dev_evaluations({"run_limits": {"max_dev_evaluations": 1000}}), 1000)

        for bad_cap in (True, False, -1, 1001, 1.5, "40"):
            with self.subTest(bad_cap=bad_cap), self.assertRaises(OpenRSIError):
                model_preflight.track_max_dev_evaluations({"run_limits": {"max_dev_evaluations": bad_cap}})

    def test_model_preflight_check_funded_package_with_track_caps(self):
        evaluation = {"max_model_credits": 5, "limits": {"max_seconds": 1200}}

        # Valid caps: 0, positive cap, and omitted cap.
        for cap, expected_cap in ((0, 0), (40, 40), (..., None)):
            catalog = _hosted_catalog(
                source_sha256=self.src_hash,
                tools_sha256=self.tls_hash,
                max_dev_evaluations=cap,
            )
            with self.subTest(cap=cap), patch.object(
                model_preflight.transport, "fetch", return_value=json.dumps(catalog).encode()
            ):
                hosted, tools_sha, track_doc = model_preflight.check_funded_package(
                    "demo-pkg",
                    release="v1",
                    source_sha256=self.src_hash,
                    tools_sha256=self.tls_hash,
                    track_id="demo-sprint",
                    evaluation=evaluation,
                    base="https://verifier.example.test",
                )
            self.assertEqual(hosted["id"], "demo-pkg")
            self.assertEqual(tools_sha, self.tls_hash)
            self.assertEqual(track_doc["id"], "demo-sprint")
            self.assertEqual(model_preflight.track_max_dev_evaluations(track_doc), expected_cap)

        # Invalid max_dev_evaluations in hosted catalog fails closed inside check_funded_package.
        for bad_cap in (-1, True, False, 1001, 2.5, "10"):
            catalog = _hosted_catalog(
                source_sha256=self.src_hash,
                tools_sha256=self.tls_hash,
                max_dev_evaluations=bad_cap,
            )
            with self.subTest(bad_cap=bad_cap), patch.object(
                model_preflight.transport, "fetch", return_value=json.dumps(catalog).encode()
            ), self.assertRaises(OpenRSIError):
                model_preflight.check_funded_package(
                    "demo-pkg",
                    release="v1",
                    source_sha256=self.src_hash,
                    tools_sha256=self.tls_hash,
                    track_id="demo-sprint",
                    evaluation=evaluation,
                    base="https://verifier.example.test",
                )

        # Evaluation exceeding track max_seconds or max_model_credits fails closed.
        strict_catalog = _hosted_catalog(
            source_sha256=self.src_hash,
            tools_sha256=self.tls_hash,
            max_seconds=600,
            max_model_credits=4,
            max_dev_evaluations=10,
        )
        for bad_eval in (
            {"max_model_credits": 4, "limits": {"max_seconds": 601}},
            {"max_model_credits": 5, "limits": {"max_seconds": 600}},
        ):
            with self.subTest(bad_eval=bad_eval), patch.object(
                model_preflight.transport, "fetch", return_value=json.dumps(strict_catalog).encode()
            ), self.assertRaisesRegex(OpenRSIError, "permits --max-seconds"):
                model_preflight.check_funded_package(
                    "demo-pkg",
                    release="v1",
                    source_sha256=self.src_hash,
                    tools_sha256=self.tls_hash,
                    track_id="demo-sprint",
                    evaluation=bad_eval,
                    base="https://verifier.example.test",
                )

    def test_load_track_document_validates_id_max_dev_evaluations_and_max_model_tokens(self):
        selected = {"id": "demo-pkg", "release": "v1"}

        valid_path = self.root / "valid-track.json"
        write_json(
            valid_path,
            {
                "schema_version": 1,
                "kind": "research-track",
                "id": "demo-sprint",
                "problem": selected,
                "run_limits": {
                    "max_seconds": 1200,
                    "max_model_credits": 20,
                    "max_model_tokens": 500000,
                    "max_dev_evaluations": 0,
                },
            },
        )
        loaded = legacy_local.load_track_document(valid_path, selected)
        self.assertEqual(loaded["id"], "demo-sprint")
        self.assertEqual(
            loaded["run_limits"],
            {
                "max_seconds": 1200,
                "max_model_credits": 20.0,
                "max_model_tokens": 500000,
                "max_dev_evaluations": 0,
            },
        )
        self.assertIsNone(loaded["runtime"])

        # max_model_tokens may be explicitly null; max_dev_evaluations may be up to 1000.
        null_tokens_path = self.root / "null-tokens-track.json"
        write_json(
            null_tokens_path,
            {
                "schema_version": 1,
                "kind": "research-track",
                "problem": selected,
                "run_limits": {"max_model_tokens": None, "max_dev_evaluations": 1000},
            },
        )
        loaded_null = legacy_local.load_track_document(null_tokens_path, selected)
        self.assertIsNone(loaded_null["id"])
        self.assertEqual(
            loaded_null["run_limits"],
            {"max_model_tokens": None, "max_dev_evaluations": 1000},
        )

        # Reject invalid id, max_dev_evaluations, and max_model_tokens (bool, negative, out-of-range, non-int).
        bad_payloads = [
            ("id-int", {"id": 123}),
            ("id-bool", {"id": True}),
            ("id-empty", {"id": ""}),
            ("id-blank", {"id": "   "}),
            ("id-null", {"id": None}),
            ("dev-bool-true", {"run_limits": {"max_dev_evaluations": True}}),
            ("dev-bool-false", {"run_limits": {"max_dev_evaluations": False}}),
            ("dev-negative", {"run_limits": {"max_dev_evaluations": -1}}),
            ("dev-over-max", {"run_limits": {"max_dev_evaluations": 1001}}),
            ("dev-float", {"run_limits": {"max_dev_evaluations": 12.5}}),
            ("dev-str", {"run_limits": {"max_dev_evaluations": "10"}}),
            ("tokens-bool-true", {"run_limits": {"max_model_tokens": True}}),
            ("tokens-bool-false", {"run_limits": {"max_model_tokens": False}}),
            ("tokens-zero", {"run_limits": {"max_model_tokens": 0}}),
            ("tokens-negative", {"run_limits": {"max_model_tokens": -10}}),
            ("tokens-float", {"run_limits": {"max_model_tokens": 10.5}}),
            ("tokens-str", {"run_limits": {"max_model_tokens": "100"}}),
            ("seconds-bool", {"run_limits": {"max_seconds": True}}),
            ("credits-bool", {"run_limits": {"max_model_credits": True}}),
        ]
        for label, body in bad_payloads:
            with self.subTest(label=label):
                path = self.root / f"bad-{label}.json"
                write_json(path, {"schema_version": 1, "kind": "research-track", **body})
                with self.assertRaises(OpenRSIError):
                    legacy_local.load_track_document(path, selected)

    def test_resolve_package_limits_and_build_package_spec_dev_eval_caps(self):
        # Default is 200.
        self.assertEqual(local_package.resolve_package_limits(self.env)["interactive_submissions_limit"], 200)

        # env.run_limits.max_dev_evaluations is respected (including 0) and overridden by explicit run_limits.
        env_with_cap = {**self.env, "run_limits": {"max_dev_evaluations": 50}}
        self.assertEqual(local_package.resolve_package_limits(env_with_cap)["interactive_submissions_limit"], 50)
        self.assertEqual(
            local_package.resolve_package_limits(env_with_cap, run_limits={"max_dev_evaluations": 0})[
                "interactive_submissions_limit"
            ],
            0,
        )
        self.assertEqual(
            local_package.resolve_package_limits(env_with_cap, run_limits={"max_dev_evaluations": 12})[
                "interactive_submissions_limit"
            ],
            12,
        )

        for bad_limits in ("not-a-dict", {"max_dev_evaluations": True}, {"max_dev_evaluations": -1}, {"max_dev_evaluations": 1001}):
            with self.subTest(bad_limits=bad_limits), self.assertRaises(OpenRSIError):
                local_package.resolve_package_limits(self.env, run_limits=bad_limits)  # type: ignore[arg-type]

        common_kwargs = dict(
            run_id="local-0123456789abcdef",
            problem_dir=self.problem,
            tools_root=self.tools,
            source_sha256=self.src_hash,
            tools_sha256=self.tls_hash,
            evaluator_image="sha256:" + "a" * 64,
            gateway_image="sha256:" + "b" * 64,
            architecture="arm64",
            harness_dir=self.live_harness,
            harness_image="sha256:" + "c" * 64,
            harness_entrypoint=["python3", "/opt/harness/agent.py"],
            env=self.env,
            output_dir=self.root / "out",
            max_seconds=1200,
            max_model_credits=10,
            interactive_evaluation=True,
        )
        spec_zero = local_package.build_package_spec(**common_kwargs, interactive_submissions_limit=0)
        self.assertEqual(spec_zero["interactive_evaluation"]["submissions_limit"], 0)

        spec_override = local_package.build_package_spec(
            **common_kwargs,
            run_limits={"max_dev_evaluations": 40},
            interactive_submissions_limit=15,
        )
        self.assertEqual(spec_override["interactive_evaluation"]["submissions_limit"], 15)

        spec_from_run_limits = local_package.build_package_spec(
            **common_kwargs,
            run_limits={"max_dev_evaluations": 35},
        )
        self.assertEqual(spec_from_run_limits["interactive_evaluation"]["submissions_limit"], 35)

        for bad_limit in (True, False, -1, 1001, "10"):
            with self.subTest(bad_limit=bad_limit), self.assertRaises(OpenRSIError):
                local_package.build_package_spec(**common_kwargs, interactive_submissions_limit=bad_limit)  # type: ignore[arg-type]

    def _run_cli_stubbed(self, argv: list[str], *, seen_specs: list[tuple[dict, bool]] | None = None):
        specs = seen_specs if seen_specs is not None else []

        def fake_exec(root, spec_path, *, validate_only=False, output_dir=None, **kwargs):
            spec = json.loads(Path(spec_path).read_text())
            specs.append((spec, validate_only))
            if not validate_only and output_dir is not None:
                (output_dir / "usage").mkdir(parents=True, exist_ok=True)
                write_json(output_dir / "usage/summary.json", {"usage": {"normalized_usd": 0, "model_requests": 0}})
                write_json(output_dir / "result.json", {"schema_version": 1, "evaluation": {"status": "evaluated", "score": 1}})
                write_json(output_dir / "record.json", {"schema_version": 1, "type": "package-run", "data": {"status": "completed"}})
            return 0, "ok", ""

        out, err = io.StringIO(), io.StringIO()
        with patch.object(local_package, "resolve_target_architecture", return_value="arm64"), \
                patch.object(
                    local_package,
                    "build_harness_image",
                    return_value=(
                        "sha256:" + "1" * 64,
                        ["python3", "/opt/harness/agent.py"],
                        {"id": "demo-harness", "version": "a" * 64, "document": {"title": "Demo"}},
                    ),
                ), \
                patch.object(local_package, "ensure_evaluator_image", return_value="sha256:" + "2" * 64), \
                patch.object(local_package, "ensure_gateway_image", return_value="sha256:" + "3" * 64), \
                patch.object(local_package, "execute_run_package", side_effect=fake_exec), \
                redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue(), specs

    def test_track_without_track_file_fails_closed_for_offline_and_local_only(self):
        cases = (
            ("explicit-offline", self.live_harness, ["--offline", "--prepare-only"]),
            ("implicit-offline", self.offline_harness, ["--prepare-only"]),
            ("local-only-prepare", self.live_harness, ["--local-only", "--prepare-only"]),
            ("local-only-live", self.live_harness, ["--local-only"]),
        )
        for label, harness, flags in cases:
            with self.subTest(label=label):
                state = self.root / f"state-{label}"
                code, out, err, specs = self._run_cli_stubbed([
                    "--state", str(state), "local", "run", str(harness),
                    "--problem-dir", str(self.problem),
                    "--openrsi-problems", str(self.tools),
                    "--dungeness-dir", str(self.dungeness),
                    "--track", "demo-sprint",
                    *flags,
                ])
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn(
                    "--track requires hosted catalog verification; pass --track-file for --offline or --local-only runs.",
                    err,
                )
                self.assertEqual(specs, [])
                self.assertFalse(list(state.glob("local/*/run.json")))

    def test_track_with_track_file_matching_mismatching_non_string_and_omitted_id(self):
        # Matching id under --offline validates track_id, applies max_dev_evaluations=0, and stamps track_id.
        matching_file = self.root / "matching-track.json"
        write_json(
            matching_file,
            {
                "schema_version": 1,
                "kind": "research-track",
                "id": "demo-sprint",
                "problem": {"id": "demo-pkg", "release": "v1"},
                "run_limits": {"max_dev_evaluations": 0},
            },
        )
        for label, flags in (
            ("offline", ["--offline", "--prepare-only"]),
            ("local-only", ["--local-only", "--prepare-only"]),
        ):
            with self.subTest(label=label):
                state = self.root / f"state-match-{label}"
                code, out, err, specs = self._run_cli_stubbed([
                    "--state", str(state), "local", "run", str(self.live_harness),
                    "--problem-dir", str(self.problem),
                    "--openrsi-problems", str(self.tools),
                    "--dungeness-dir", str(self.dungeness),
                    "--track", "demo-sprint",
                    "--track-file", str(matching_file),
                    *flags,
                ])
                self.assertEqual(code, 0, err)
                meta = json.loads(out)
                self.assertEqual(meta["track_id"], "demo-sprint")
                self.assertEqual(read_json(Path(meta["artifacts"]) / "run.json")["track_id"], "demo-sprint")
                self.assertEqual(specs[0][0]["interactive_evaluation"]["submissions_limit"], 0)

        # Mismatching id fails closed.
        mismatch_file = self.root / "mismatch-track.json"
        write_json(
            mismatch_file,
            {
                "schema_version": 1,
                "kind": "research-track",
                "id": "other-track",
                "problem": {"id": "demo-pkg", "release": "v1"},
            },
        )
        code, _, err, specs = self._run_cli_stubbed([
            "--state", str(self.root / "state-mismatch"), "local", "run", str(self.live_harness),
            "--problem-dir", str(self.problem),
            "--openrsi-problems", str(self.tools),
            "--dungeness-dir", str(self.dungeness),
            "--track", "demo-sprint",
            "--track-file", str(mismatch_file),
            "--offline", "--prepare-only",
        ])
        self.assertEqual(code, 1)
        self.assertIn("does not match track file id", err)
        self.assertEqual(specs, [])

        # Non-string, empty, or null id in track file fails closed.
        for label, bad_id in (("int", 42), ("bool", True), ("empty", ""), ("null", None), ("list", ["demo-sprint"])):
            with self.subTest(bad_id=label):
                bad_file = self.root / f"bad-id-{label}.json"
                write_json(
                    bad_file,
                    {
                        "schema_version": 1,
                        "kind": "research-track",
                        "id": bad_id,
                        "problem": {"id": "demo-pkg", "release": "v1"},
                    },
                )
                code, _, err, specs = self._run_cli_stubbed([
                    "--state", str(self.root / f"state-bad-id-{label}"), "local", "run", str(self.live_harness),
                    "--problem-dir", str(self.problem),
                    "--openrsi-problems", str(self.tools),
                    "--dungeness-dir", str(self.dungeness),
                    "--track", "demo-sprint",
                    "--track-file", str(bad_file),
                    "--offline", "--prepare-only",
                ])
                self.assertEqual(code, 1)
                self.assertIn("Track file id must be a non-empty string", err)
                self.assertEqual(specs, [])

        # Track file omitting "id" under --offline/--local-only never stamps unverified track_id into run.json.
        no_id_file = self.root / "no-id-track.json"
        write_json(
            no_id_file,
            {
                "schema_version": 1,
                "kind": "research-track",
                "problem": {"id": "demo-pkg", "release": "v1"},
                "run_limits": {"max_dev_evaluations": 12},
            },
        )
        state_no_id = self.root / "state-no-id"
        code, out, err, specs = self._run_cli_stubbed([
            "--state", str(state_no_id), "local", "run", str(self.live_harness),
            "--problem-dir", str(self.problem),
            "--openrsi-problems", str(self.tools),
            "--dungeness-dir", str(self.dungeness),
            "--track", "demo-sprint",
            "--track-file", str(no_id_file),
            "--offline", "--prepare-only",
        ])
        self.assertEqual(code, 0, err)
        meta = json.loads(out)
        self.assertNotIn("track_id", meta)
        self.assertNotIn("track_id", read_json(Path(meta["artifacts"]) / "run.json"))
        self.assertEqual(specs[0][0]["interactive_evaluation"]["submissions_limit"], 12)

    def test_prepare_only_with_track_verifies_hosted_catalog_and_enforces_limits(self):
        # Success path: hosted track verifies package, limits, and enforces max_dev_evaluations in spec.json.
        for cap in (0, 25):
            catalog = _hosted_catalog(
                source_sha256=self.src_hash,
                tools_sha256=self.tls_hash,
                max_seconds=3600,
                max_model_credits=10,
                max_dev_evaluations=cap,
            )
            state = self.root / f"state-prep-ok-{cap}"
            with self.subTest(cap=cap), patch.object(
                model_preflight.transport, "fetch", return_value=json.dumps(catalog).encode()
            ) as fetch_mock:
                code, out, err, specs = self._run_cli_stubbed([
                    "--state", str(state), "local", "run", str(self.live_harness),
                    "--problem-dir", str(self.problem),
                    "--openrsi-problems", str(self.tools),
                    "--dungeness-dir", str(self.dungeness),
                    "--track", "demo-sprint",
                    "--prepare-only",
                ])
            self.assertEqual(code, 0, err)
            fetch_mock.assert_called_once()
            meta = json.loads(out)
            self.assertEqual(meta["track_id"], "demo-sprint")
            self.assertEqual(read_json(Path(meta["artifacts"]) / "run.json")["track_id"], "demo-sprint")
            self.assertEqual(specs[0][0]["interactive_evaluation"]["submissions_limit"], cap)
            self.assertTrue(specs[0][1])

        # Failure path: evaluation exceeds track max_seconds -> fails closed BEFORE building or writing run.json.
        strict_catalog = _hosted_catalog(
            source_sha256=self.src_hash,
            tools_sha256=self.tls_hash,
            max_seconds=1200,
            max_model_credits=10,
            max_dev_evaluations=25,
        )
        state_fail = self.root / "state-prep-fail"
        with patch.object(
            model_preflight.transport, "fetch", return_value=json.dumps(strict_catalog).encode()
        ), patch.object(
            local_package, "build_harness_image", side_effect=AssertionError("must not build on track limit failure")
        ):
            err = io.StringIO()
            with redirect_stderr(err):
                code = main([
                    "--state", str(state_fail), "local", "run", str(self.live_harness),
                    "--problem-dir", str(self.problem),
                    "--openrsi-problems", str(self.tools),
                    "--dungeness-dir", str(self.dungeness),
                    "--track", "demo-sprint",
                    "--prepare-only",
                ])
        self.assertEqual(code, 1)
        self.assertIn("permits --max-seconds 1200", err.getvalue())
        self.assertFalse(list(state_fail.glob("local/*/run.json")))

        # Failure path: unknown hosted track fails closed without stamping run.json.
        state_unknown = self.root / "state-prep-unknown"
        with patch.object(
            model_preflight.transport, "fetch", return_value=json.dumps(strict_catalog).encode()
        ):
            code, _, err, specs = self._run_cli_stubbed([
                "--state", str(state_unknown), "local", "run", str(self.live_harness),
                "--problem-dir", str(self.problem),
                "--openrsi-problems", str(self.tools),
                "--dungeness-dir", str(self.dungeness),
                "--track", "unknown-track",
                "--prepare-only",
            ])
        self.assertEqual(code, 1)
        self.assertIn("Choose a unique track", err)
        self.assertEqual(specs, [])
        self.assertFalse(list(state_unknown.glob("local/*/run.json")))

    def test_live_run_rejects_local_track_file_cap_exceeding_hosted_track_cap(self):
        track_file = self.root / "too-high-cap.json"
        write_json(
            track_file,
            {
                "schema_version": 1,
                "kind": "research-track",
                "id": "demo-sprint",
                "problem": {"id": "demo-pkg", "release": "v1"},
                "run_limits": {"max_dev_evaluations": 50},
            },
        )
        catalog = _hosted_catalog(
            source_sha256=self.src_hash,
            tools_sha256=self.tls_hash,
            max_seconds=3600,
            max_model_credits=20,
            max_dev_evaluations=20,
        )
        with patch.object(
            model_preflight.transport, "fetch", return_value=json.dumps(catalog).encode()
        ), patch.object(
            local_package.legacy_local, "credential_input", side_effect=AssertionError("must not read creds")
        ):
            code, _, err, specs = self._run_cli_stubbed([
                "--state", str(self.root / "state-cap-exceeded"), "local", "run", str(self.live_harness),
                "--problem-dir", str(self.problem),
                "--openrsi-problems", str(self.tools),
                "--dungeness-dir", str(self.dungeness),
                "--track", "demo-sprint",
                "--track-file", str(track_file),
            ])
        self.assertEqual(code, 1)
        self.assertIn("permits at most 20 dev evaluations (requested 50)", err)
        self.assertEqual(specs, [])


if __name__ == "__main__":
    unittest.main()
