from contextlib import ExitStack, contextmanager, nullcontext
import io
import json
import os
from pathlib import Path
import string
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from hypothesis import given, strategies as st

from openrsi_space.harnesses import executable
from test_ecdsa_evaluator_usage_events import SERVERS, gateway_digest, load_server
from regression_settings import REGRESSION_EXAMPLE_SETTINGS, install_temporary_hypothesis_storage


setUpModule = install_temporary_hypothesis_storage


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
    with (
        patch.dict(os.environ, {}, clear=True),
        patch.dict(sys.modules, {"grade": Mock(INVALID_SCORE=INVALID_SCORE, score_candidate=scorer)}),
    ):
        module = load_server(path, "openrsi_evaluator_regression_fixture")
    with ExitStack() as stack:
        # Only the historical sidecar owns a usage directory; benchmark-sh is stateless.
        if hasattr(module, "USAGE_DIR"):
            stack.enter_context(patch.object(module, "USAGE_DIR", usage))
        yield module


def _ledger(module):
    return patch.object(module, "_record") if hasattr(module, "_record") else nullcontext()


class CandidateScoringTests(unittest.TestCase):
    @REGRESSION_EXAMPLE_SETTINGS
    @given(files=st.dictionaries(EVALUATOR_NAMES, SOURCE_TEXT, min_size=1, max_size=4),
           score=st.integers(min_value=1, max_value=1000))
    def test_osp_008_returns_every_distinct_passing_candidate_for_gateway_retention(self, files, score):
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
            retained = {}
            with _evaluator(SERVERS[0], usage, scorer) as module:
                for candidate, _, status in candidates:
                    code, response = _score_response(module, _candidate_archive({
                        name: text.encode("utf-8") for name, text in candidate.items()
                    }))
                    self.assertEqual((code, response["status"]), (200, status))
                    if status == "ok":
                        snapshot = response["retained_candidate"]
                        self.assertEqual(snapshot["files"], candidate)
                        self.assertEqual(snapshot["candidate_sha256"], response["candidate_sha256"])
                        # The gateway refuses a snapshot whose canonical digest differs.
                        self.assertEqual(gateway_digest(snapshot["files"]), response["candidate_sha256"])
                        retained[response["candidate_sha256"]] = candidate
                    else:
                        self.assertNotIn("retained_candidate", response)
            self.assertEqual(len(retained), 2)
            self.assertEqual(list(usage.iterdir()), [])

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
            for path, source in zip(SERVERS, (_candidate_archive({"mod.rs": raw}), raw), strict=True):
                scorer = Mock(return_value={
                    "status": status, "score": score, "avg_toffoli": None, "peak_qubits": None,
                    "stdout_tail": stdout, "stderr_tail": stderr,
                })
                with _evaluator(path, Path(temporary), scorer) as module, _ledger(module):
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
        with tempfile.TemporaryDirectory() as temporary:
            usage = Path(temporary)
            (usage / ".event-token").write_text(token + "\n", encoding="utf-8")
            scorer = Mock(return_value={
                "status": status, "score": 14 if success else INVALID_SCORE,
                "avg_toffoli": 7 if success else None, "peak_qubits": 2 if success else None,
            })
            with (
                _evaluator(SERVERS[0], usage, scorer) as module,
                patch.dict("os.environ", {"DUNGENESS_EVENT_URL": "https://offline.invalid/internal/events",
                                          "TESTBED_USAGE_DIR": str(usage)}),
                patch("urllib.request.urlopen", side_effect=AssertionError("no events")) as send,
            ):
                code, response = _score_response(module, _candidate_archive({"mod.rs": raw}))
            self.assertEqual((code, response["status"]), (200, status))
            send.assert_not_called()
            self.assertNotIn(token, json.dumps(response))
            self.assertEqual(sorted(p.name for p in usage.iterdir()), [".event-token"])
        for path, source in zip(SERVERS[1:], (raw,), strict=True):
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
            with _evaluator(SERVERS[0], Path(temporary), scorer) as module:
                code, response = _score_response(module, _candidate_archive({**valid, invalid_path: bad_content}))
                self.assertEqual((code, response["status"]), (200, "screen_rejected"))
                self.assertEqual(response.get("screening_findings"), expected)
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
